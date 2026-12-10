"""Routines: schedules, storage, unattended runs, the scheduler, routes and the agent tool."""
import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("ASRAR_CHECKPOINTS", "0")
os.environ["ASRAR_ROUTINES"] = "0"  # no scheduler against the real database

from core import memory, routines
from api.routes import chat as chat_routes


def fake_turn(events, delay=0.0):
    async def turn_events(req, conversation_id, workspace_path=None):
        fake_turn.calls.append({"message": req.message, "runtime": req.runtime, "workspace": workspace_path,
                                "permission_mode": req.permission_mode, "force_model": req.force_model})
        yield {"conversation_id": conversation_id}
        for event in events:
            if delay:
                await asyncio.sleep(delay)
            if callable(event):
                event = await event()
            yield event
    return turn_events


fake_turn.calls = []


class ScheduleTest(unittest.TestCase):
    def test_interval_daily_once(self):
        start = datetime(2026, 12, 11, 9, 0)  # a Friday
        self.assertEqual(routines.next_run(routines.normalize_trigger({"kind": "interval", "minutes": 90}), start),
                         datetime(2026, 12, 11, 10, 30))
        weekdays = routines.normalize_trigger({"kind": "daily", "time": "8:05", "days": "weekdays"})
        self.assertEqual(weekdays["days"], [0, 1, 2, 3, 4])
        self.assertEqual(routines.next_run(weekdays, start), datetime(2026, 12, 14, 8, 5))
        later_today = routines.normalize_trigger({"kind": "daily", "time": "17:00"})
        self.assertEqual(routines.next_run(later_today, start), datetime(2026, 12, 11, 17, 0))
        custom = routines.normalize_trigger({"kind": "daily", "time": "07:00", "days": "mon,wed"})
        self.assertEqual(routines.describe_trigger(custom), "Mon, Wed at 07:00")
        once = routines.normalize_trigger({"kind": "once", "at": "2026-12-24T09:00"})
        self.assertEqual(routines.next_run(once, start), datetime(2026, 12, 24, 9, 0))
        self.assertIsNone(routines.next_run(once, datetime(2026, 12, 25)))
        self.assertIsNone(routines.next_run({"kind": "manual"}, start))

    def test_bad_schedules_are_explained(self):
        for trigger in ({"kind": "interval", "minutes": 0}, {"kind": "daily", "time": "25:00"},
                        {"kind": "daily", "time": "08:00", "days": "someday"}, {"kind": "once", "at": "soon"},
                        {"kind": "hourly"}):
            with self.assertRaises(routines.RoutineError):
                routines.normalize_trigger(trigger)


class RoutineDbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = patch.object(memory, "DB_PATH", Path(self.tmp.name) / "test.db")
        self.db.start()
        memory.init_db()
        routines.init_tables()
        self.folder = Path(self.tmp.name) / "work"
        self.folder.mkdir()
        fake_turn.calls.clear()

    def tearDown(self):
        routines._active.clear()
        self.db.stop()
        self.tmp.cleanup()

    def make(self, **extra):
        return routines.create({"name": "Summary", "prompt": "Summarize the folder.", "workspace": str(self.folder), **extra})

    async def finish(self, routine_id):
        run = routines._active.get(routine_id)
        if run and run.task:
            await run.task


class StorageTest(RoutineDbTest):
    def test_create_update_delete(self):
        routine = self.make(trigger={"kind": "daily", "time": "08:00", "days": "weekdays"})
        self.assertEqual(routine["permission_mode"], "workspace-write")  # safe default
        self.assertTrue(routine["next_run_at"])
        self.assertEqual(len(routine["webhook_token"]), 32)
        self.assertNotIn("webhook_token", routines.public(routine))
        paused = routines.update(routine["id"], {"enabled": False})
        self.assertIsNone(paused["next_run_at"])
        with self.assertRaises(routines.RoutineError):
            routines.update(routine["id"], {"permission_mode": "root"})
        with self.assertRaises(routines.RoutineError):
            routines.create({"name": "x", "prompt": "y", "workspace": str(self.folder / "missing")})
        self.assertTrue(asyncio.run(routines.delete(routine["id"])))
        self.assertEqual(routines.all_routines(), [])

    def test_token_lookup_and_rotation(self):
        routine = self.make()
        self.assertEqual(routines.by_token(routine["webhook_token"])["id"], routine["id"])
        self.assertIsNone(routines.by_token("wrong-token-wrong-token-1234"))
        self.assertIsNone(routines.by_token("../etc"))
        rotated = routines.rotate_token(routine["id"])
        self.assertNotEqual(rotated["webhook_token"], routine["webhook_token"])
        self.assertIsNone(routines.by_token(routine["webhook_token"]))


class RunTest(RoutineDbTest):
    def test_run_saves_its_own_chat_and_result(self):
        routine = self.make(runtime="api", models={"force_model": "demo-model"}, permission_mode="read-only")

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"token": "All "}, {"token": "good."},
                                                                     {"done": True, "response": "All good."}])):
                state = await routines.start(routine["id"])
                await self.finish(routine["id"])
            return state
        state = asyncio.run(run())
        call = fake_turn.calls[0]
        self.assertIn("Nobody is watching this run", call["message"])
        self.assertIn("Summarize the folder.", call["message"])
        self.assertEqual(call["workspace"], str(self.folder))
        self.assertEqual(call["permission_mode"], "read-only")
        self.assertEqual(call["force_model"], "demo-model")
        self.assertTrue(memory.get_conversation(state["conversation_id"])["title"].startswith("Summary · "))
        [row] = routines.runs(routine["id"])
        self.assertEqual((row["status"], row["summary"], row["trigger_kind"]), ("done", "All good.", "manual"))
        self.assertEqual(routines._active, {})

    def test_approval_wait_shows_needs_you(self):
        routine = self.make()
        seen = []

        async def check():
            seen.append(routines.runs(routine["id"])[0]["status"])
            return {"approval_resolved": True}

        async def run():
            events = [{"question_required": True, "kind": "approval"}, check, {"done": True, "response": "ok"}]
            with patch.object(chat_routes, "turn_events", fake_turn(events)):
                await routines.start(routine["id"])
                await self.finish(routine["id"])
        asyncio.run(run())
        self.assertEqual(seen, ["needs_you"])
        self.assertEqual(routines.runs(routine["id"])[0]["status"], "done")

    def test_errors_timeouts_overlap_and_no_self_spawning(self):
        routine = self.make()

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"error": "provider down"}])):
                await routines.start(routine["id"])
                await self.finish(routine["id"])
            self.assertEqual(routines.runs(routine["id"])[0]["status"], "failed")
            self.assertIn("provider down", routines.runs(routine["id"])[0]["error"])

            with patch.object(chat_routes, "turn_events", fake_turn([{"token": "x"}] * 50, delay=0.05)):
                await routines.start(routine["id"])
                with self.assertRaises(routines.RoutineError):
                    await routines.start(routine["id"])  # never overlaps itself
                self.assertTrue(await routines.stop(routine["id"]))
            self.assertEqual(routines.runs(routine["id"])[0]["status"], "stopped")

            with memory._conn() as c:  # a limit far below the 1-minute minimum, for the test
                c.execute("UPDATE routines SET max_minutes=0 WHERE id=?", (routine["id"],))
            with patch.object(chat_routes, "turn_events", fake_turn([{"token": "x"}] * 5, delay=0.05)):
                await routines.start(routine["id"])
                await self.finish(routine["id"])
            self.assertEqual(routines.runs(routine["id"])[0]["status"], "timed_out")

            token = routines.in_routine.set("other")
            try:
                with self.assertRaises(routines.RoutineError):
                    routines.create({"name": "spawn", "prompt": "more", "workspace": str(self.folder)})
                with self.assertRaises(routines.RoutineError):
                    await routines.start(routine["id"])
            finally:
                routines.in_routine.reset(token)
        asyncio.run(run())


class SchedulerTest(RoutineDbTest):
    def test_due_runs_start_and_missed_runs_follow_catch_up(self):
        due = self.make(name="due", trigger={"kind": "interval", "minutes": 60})
        skip = self.make(name="skip", trigger={"kind": "interval", "minutes": 60}, catch_up=False)
        once = self.make(name="once", trigger={"kind": "once", "at": "2026-12-24T09:00"})
        for routine in (due, skip, once):
            with memory._conn() as c:
                c.execute("UPDATE routines SET next_run_at=? WHERE id=?", ("2026-12-10T08:00:00", routine["id"]))

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "ok"}])):
                started = await routines.tick(datetime(2026, 12, 10, 12, 0), startup=True)
                for routine_id in started:
                    await self.finish(routine_id)
            return started
        started = asyncio.run(run())
        self.assertEqual(set(started), {due["id"], once["id"]})
        self.assertEqual(routines.runs(due["id"])[0]["trigger_kind"], "catch_up")
        self.assertEqual(routines.runs(skip["id"]), [])  # missed and not caught up...
        self.assertEqual(routines.get(skip["id"])["next_run_at"], "2026-12-10T13:00:00")  # ...but rescheduled
        self.assertFalse(routines.get(once["id"])["enabled"])  # a one-off turns itself off
        self.assertEqual(asyncio.run(routines.tick(datetime(2026, 12, 10, 12, 5))), [])

    def test_on_time_run_is_a_schedule_run(self):
        routine = self.make(trigger={"kind": "interval", "minutes": 30})
        with memory._conn() as c:
            c.execute("UPDATE routines SET next_run_at=? WHERE id=?", ("2026-12-10T12:00:00", routine["id"]))

        async def run():
            with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "ok"}])):
                started = await routines.tick(datetime(2026, 12, 10, 12, 0, 10))
                await self.finish(routine["id"])
            return started
        self.assertEqual(asyncio.run(run()), [routine["id"]])
        self.assertEqual(routines.runs(routine["id"])[0]["trigger_kind"], "schedule")


class RouteAndToolTest(RoutineDbTest):
    def test_routes_and_web_trigger(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from api.routes import routines as routine_routes
        app = FastAPI()
        app.include_router(routine_routes.router, prefix="/routines")
        client = TestClient(app)
        headers = {"X-Asrar-Client": "desktop-v1"}
        self.assertEqual(client.get("/routines").status_code, 403)  # the app only
        created = client.post("/routines", headers=headers, json={
            "name": "Hook", "prompt": "Handle the input.", "workspace": str(self.folder)}).json()
        self.assertEqual(created["schedule"], "Only when started")
        self.assertEqual(client.post("/routines", headers=headers, json={"name": "x"}).status_code, 400)
        token = routines.get(created["id"])["webhook_token"]
        self.assertTrue(created["webhook_path"].endswith(token))
        self.assertEqual(client.post("/routines/hook/not-a-real-token-at-all-123").status_code, 404)
        with patch.object(chat_routes, "turn_events", fake_turn([{"done": True, "response": "ok"}])):
            response = client.post(f"/routines/hook/{token}", json={"input": "order #42"})
            self.assertEqual(response.status_code, 200)
        self.assertIn("order #42", fake_turn.calls[-1]["message"])
        client.patch(f"/routines/{created['id']}", headers=headers, json={"enabled": False})
        self.assertEqual(client.post(f"/routines/hook/{token}").status_code, 409)

    def test_agent_tool(self):
        from core import agent, permissions, tool_catalog, workspace

        async def run():
            with workspace.scope(self.folder):
                made = await agent._dispatch_tool("manage_routine", {
                    "action": "create", "name": "Morning", "prompt": "Check the inbox folder.",
                    "daily_at": "09:00", "days": "weekdays"}, "chat-1")
                listing = await agent._dispatch_tool("manage_routine", {"action": "list"}, "chat-1")
                bad = await agent._dispatch_tool("manage_routine", {"action": "create", "name": "x", "prompt": "y",
                                                                    "every_minutes": 0}, "chat-1")
            return made, listing, bad
        made, listing, bad = asyncio.run(run())
        self.assertIn("Weekdays at 09:00", made)
        self.assertIn(str(self.folder), made)
        self.assertIn("Morning", listing)
        self.assertTrue(bad.startswith("Error:"))
        self.assertEqual(permissions.tool_class("manage_routine"), permissions.EXEC)
        self.assertIn("manage_routine", tool_catalog.GROUPS["automation"])


if __name__ == "__main__":
    unittest.main()
