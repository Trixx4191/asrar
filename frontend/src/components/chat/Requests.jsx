import { useState } from "react";
import Icon from "../Icon";
import { Sheet } from "../ui/Sheet";
import { Button, Tile } from "../ui/Controls";
import DiffView from "./DiffView";
import { permissionMode } from "../../permissions";

// What an approval would actually do: the command, code, patch or new file
// content, rather than the raw JSON arguments.
export function approvalPreview(detail) {
  if (!detail) return null;
  let args;
  try { args = JSON.parse(detail); } catch { return { kind: "text", text: detail }; } // clipped JSON: show it as is
  if (!args || typeof args !== "object") return { kind: "text", text: detail };
  if (typeof args.command === "string") return { kind: "code", text: args.command };
  if (typeof args.code === "string") return { kind: "code", text: args.code };
  if (typeof args.patch === "string") return { kind: "diff", text: args.patch };
  const edits = Array.isArray(args.edits) ? args.edits : args.old_string !== undefined ? [args] : null;
  const lines = (text, mark) => String(text ?? "").split("\n").map(line => `${mark}${line}`);
  if (args.path && edits) {
    const body = edits.map(edit => [...lines(edit.old_string, "-"), ...lines(edit.new_string, "+")].join("\n")).join("\n@@\n");
    return { kind: "diff", text: `@@ ${args.path}\n${body}` };
  }
  if (args.path && typeof args.content === "string") return { kind: "diff", text: `@@ ${args.path} (new content)\n${lines(args.content, "+").join("\n")}` };
  return { kind: "text", text: detail };
}

function approvalTitle(tool) {
  if (/edit|write|patch|file changes/i.test(tool || "")) return "Allow this edit?";
  if (/command|bash|terminal|execute|run_tests/i.test(tool || "")) return "Allow this command?";
  if (/commit/i.test(tool || "")) return "Allow this commit?";
  if (/install/i.test(tool || "")) return "Allow this install?";
  return "Allow this action?";
}

export const DEFAULT_OPTIONS = [{ label: "Allow once" }, { label: "Allow for this chat" }, { label: "Deny" }];

export function approvalOptions(pending) {
  const options = pending?.questions?.[0]?.options?.length ? pending.questions[0].options : DEFAULT_OPTIONS;
  const deny = options.find(option => /deny/i.test(option.label)) || options[options.length - 1];
  return { options, deny };
}

export function ApprovalSheet({ pending, open, busy, onAnswer, onMinimize }) {
  const { options, deny } = approvalOptions(pending);
  const preview = approvalPreview(pending?.detail);
  return (
    <Sheet open={open} role="alertdialog" labelledBy="approval-title" describedBy="approval-summary" className="approval-sheet"
      busy={busy} onEscape={() => { if (!busy) onAnswer({ decision: deny.label }); }} onScrim={onMinimize}>
      {pending && <>
        <div className="big-tile"><Icon name="hand_raised_fill" /></div>
        <h2 id="approval-title">{approvalTitle(pending.tool)}</h2>
        <p id="approval-summary">{pending.summary || pending.tool}</p>
        {preview && (preview.kind === "diff"
          ? <DiffView text={preview.text} className="sheet-preview" />
          : <pre className="sheet-preview code selectable">{preview.text}</pre>)}
        <div className="actions">
          {options.map((option, index) => (
            <Button key={option.label} size="lg" disabled={busy} title={option.description}
              variant={option === deny ? "danger-text" : index === 0 ? "tint" : "gray"}
              onClick={() => onAnswer({ decision: option.label })}>{option.label}</Button>
          ))}
        </div>
        <div className="reason">
          {pending.tool}{pending.reason ? ` · ${permissionMode(pending.reason).label} mode` : ""} · Esc to decline
        </div>
      </>}
    </Sheet>
  );
}

const TITLES = { details: "Details needed", handoff: "Your turn in the browser" };

function QuestionForm({ pending, busy, onAnswer }) {
  const [answers, setAnswers] = useState({});
  const set = (id, value) => setAnswers(previous => ({ ...previous, [id]: value }));
  return (
    <form onSubmit={event => { event.preventDefault(); if (!busy) onAnswer(answers); }}>
      <div className="big-tile" style={{ background: "var(--tint-fill)" }}>
        <Icon name={pending.kind === "handoff" ? "globe" : pending.kind === "details" ? "person_crop_circle_badge_plus" : "text_bubble"} />
      </div>
      <h2 id="question-title">{TITLES[pending.kind] || "Your input is needed"}</h2>
      {pending.summary && <p>{pending.summary}</p>}
      {pending.kind === "details" && (pending.questions || []).some(question => question.isSecret) && (
        <p className="secret-note"><Icon name="lock_fill" /> Passwords are encrypted on this computer. The AI never sees them; the browser types them in for you.</p>
      )}
      {(pending.questions || []).map(question => (
        <fieldset key={question.id} className="question">
          <legend>{question.question}</legend>
          {question.options?.length > 0 && (
            <div className="options" role="radiogroup" aria-label={question.question}>
              {question.options.map(option => (
                <button key={option.label} type="button" role="radio" className="option" disabled={busy}
                  aria-checked={answers[question.id] === option.label}
                  onClick={() => question.optionsOnly ? onAnswer({ ...answers, [question.id]: option.label }) : set(question.id, option.label)}>
                  <span className="txt">{option.label}{option.description && <small>{option.description}</small>}</span>
                  <Icon name="checkmark" className="check" />
                </button>
              ))}
            </div>
          )}
          {!question.optionsOnly && <input className="text-input" type={question.isSecret ? "password" : "text"} required disabled={busy} maxLength={4000}
            autoComplete={question.isSecret ? "new-password" : "off"} aria-label={question.question}
            placeholder={question.options?.length ? "Or type an answer…" : question.isSecret ? "Stays on this computer" : "Type your answer…"}
            value={answers[question.id] || ""} onChange={event => set(question.id, event.target.value)} />}
        </fieldset>
      ))}
      {!(pending.questions || []).every(question => question.optionsOnly) && (
        <div className="actions">
          <Button type="submit" size="lg" busy={busy} disabled={busy}>{busy ? "Sending…" : "Continue"}</Button>
        </div>
      )}
    </form>
  );
}

export function QuestionSheet({ pending, open, busy, onAnswer, onMinimize }) {
  return (
    <Sheet open={open} labelledBy="question-title" className="question-sheet" busy={busy} onEscape={onMinimize} onScrim={onMinimize}
      initialFocus=".option, .text-input">
      {pending && <QuestionForm key={pending.action_id} pending={pending} busy={busy} onAnswer={onAnswer} />}
    </Sheet>
  );
}

// Sits above the message box while a request waits, so a minimised sheet
// can be brought back.
export function WaitingCard({ pending, onReview, agentName }) {
  const approval = pending.kind === "approval";
  return (
    <div className="waiting" role="status">
      <Tile icon={approval ? "hand_raised_fill" : "text_bubble"} color={approval ? "var(--orange)" : "var(--tint-fill)"} />
      <div className="txt">
        <b>{approval ? "Waiting for your approval" : pending.kind === "handoff" ? `${agentName} is waiting for you in the browser` : `${agentName} needs your input`}</b>
        <small>{pending.summary || pending.tool || "Answer to continue"}</small>
      </div>
      <Button onClick={onReview}>{approval ? "Review" : "Answer"}</Button>
    </div>
  );
}
