import { forwardRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from "react";
import Icon from "../Icon";
import { Button, Spinner } from "../ui/Controls";
import { useConfirm } from "../ui/Sheet";
import { useToast } from "../ui/Toast";
import { useScrollState } from "../shell/Toolbar";
import ChatToolbar, { ChatPickers } from "./ChatToolbar";
import Composer from "./Composer";
import EmptyState from "./EmptyState";
import PlanCard from "./PlanCard";
import { AssistantMessage, UserMessage } from "./Message";
import { ApprovalSheet, QuestionSheet, WaitingCard } from "./Requests";
import VoiceBar from "./VoiceBar";
import ArtifactPanel from "./ArtifactPanel";
import { messageArtifacts } from "./artifacts";
import { VoiceClient } from "../../voice/VoiceClient";
import { Chunker } from "../../voice/chunker";
import { apiFetch as fetch, api, API } from "../../api";
import { viewTransition } from "../../motion";
import { runtimeLabel } from "../../catalog";


// Files dropped, pasted or picked into the message box are uploaded at once and
// listed by path at the end of the message, so every runtime can read them.
export const MAX_UPLOADS = 10;
export const ATTACHED_HEADING = "Attached files:";
const hasFiles = event => Array.from(event.dataTransfer?.types || []).includes("Files");

function timeLabel(iso) {
  if (!iso) return "";
  try { return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); }
  catch { return ""; }
}

function restoreSummary(result) {
  const reverted = result?.reverted?.length || 0;
  const removed = result?.removed?.length || 0;
  if (!reverted && !removed) return "Files already matched the snapshot; nothing changed.";
  const parts = [];
  if (reverted) parts.push(`${reverted} file${reverted === 1 ? "" : "s"} put back`);
  if (removed) parts.push(`${removed} new file${removed === 1 ? "" : "s"} removed`);
  return `Restored: ${parts.join(", ")}.`;
}

// Tool calls saved in the database use the key "tool"; live ones use "name".
function normalizeToolCalls(raw) {
  return (raw || []).map(call => ({
    name: call.name || call.tool,
    args: call.args || {},
    result: call.result || "",
    success: call.success,
  }));
}

// The model choices a chat keeps for itself, like a Claude Code session's model.
const CHAT_MODEL_KEYS = ["codex_model", "reasoning_effort", "muse_model", "muse_effort", "kimi_model", "claude_model", "claude_effort"];
const chatSettingsKey = id => `asrar_chat_settings:${id}`;
function readChatSettings(id) {
  try { return JSON.parse(localStorage.getItem(chatSettingsKey(id)) || "{}") || {}; } catch { return {}; }
}
function writeChatSettings(id, settings) {
  try { localStorage.setItem(chatSettingsKey(id), JSON.stringify(settings)); } catch { /* storage full: keep it in memory */ }
}

function mapMessages(messages) {
  return (messages || []).map(m => ({
    id: m.id,
    role: m.role,
    content: m.content,
    time: timeLabel(m.created_at),
    model: m.model ? { display_name: m.model } : null,
    taskType: m.task_type || null,
    steer: m.role === "user" && m.task_type === "steer",
    resume: m.role === "user" && m.task_type === "resume",
    toolCalls: normalizeToolCalls(m.tool_calls),
  }));
}

const Chat = forwardRef(function Chat({
  // The global runtime, preferences and model are only the defaults for new chats;
  // a chat that has started keeps its own connection and model.
  preferences: globalPreferences, runtime: globalRuntime, agentName = "Asrār", models = [],
  forceModel: globalForceModel, onForceModelChange: setGlobalForceModel, onModelsChanged,
  connections, catalogs, conversations = [], onConversationsChanged, onDeleteConversation,
  onChangeSettings: changeGlobalSettings, onOpenSettings, onConnect: connectDefault, onUseApi,
  // Several chats stay mounted so a run keeps streaming while another chat is shown.
  slotKey, initialId = null, active = true, onStateChange, onNewChat,
  backgroundRun = null, // status of a routine run working in this chat, if any
}, ref) {
  const confirm = useConfirm();
  const toast = useToast();
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [conversationId, setConversationId] = useState(null);
  const [plan, setPlan] = useState([]); // the current step-by-step plan (update_plan tool)
  const [pendingApprovals, setPendingApprovals] = useState([]);
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [minimized, setMinimized] = useState(null); // action_id of a request sheet put aside
  const [contextFiles, setContextFiles] = useState([]);
  const [contextPath, setContextPath] = useState("");
  const [showContextInput, setShowContextInput] = useState(false);
  const [awayFromBottom, setAwayFromBottom] = useState(false);
  const [planMode, setPlanMode] = useState(false); // API runtime: plan without changing anything
  const [hasCheckpoints, setHasCheckpoints] = useState(false);
  const [restoreBusy, setRestoreBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [lastRestore, setLastRestore] = useState(null); // { checkpointId, undoCheckpoint } for "Undo restore"
  const [chatRuntime, setChatRuntime] = useState(null);
  const [chatSettings, setChatSettings] = useState({}); // this chat's own model choices
  const [chatFolder, setChatFolder] = useState(null); // the folder this chat works in, once it has one
  const runtime = chatRuntime || globalRuntime;
  const runtimeForChat = runtime;
  const connection = runtime === "api" ? null : connections?.[runtime];
  const preferences = globalPreferences && { ...globalPreferences, ...chatSettings };
  const forceModel = "force_model" in chatSettings ? chatSettings.force_model : globalForceModel;
  const sentSettings = useRef({});
  const [lastPrompt, setLastPrompt] = useState("");
  const [uploads, setUploads] = useState([]); // { id, name, size, type, preview, path, status, error }
  const [dragging, setDragging] = useState(false);
  const [artifact, setArtifact] = useState(null); // the document or page open in the side panel
  const [panelClosing, setPanelClosing] = useState(false);
  const openArtifact = useCallback(item => { setPanelClosing(false); setArtifact(item); }, []);
  // The panel slides out before it unmounts, while the chat slides back.
  const closeArtifact = useCallback(() => {
    setPanelClosing(true);
    setTimeout(() => { setArtifact(null); setPanelClosing(false); }, 240);
  }, []);
  const wasLoading = useRef(false);
  const dragDepth = useRef(0);
  const [statusError, setStatusError] = useState("");
  const [resumable, setResumable] = useState(null); // an unfinished task that can be continued
  // Voice mode: talk to Asrār; replies are spoken as they stream in.
  const [voiceOn, setVoiceOn] = useState(false);
  const [voiceState, setVoiceState] = useState("off");
  const [voiceLevel, setVoiceLevel] = useState(0);
  const [voiceCaption, setVoiceCaption] = useState("");
  const [voiceError, setVoiceError] = useState("");
  const [voiceLatency, setVoiceLatency] = useState("");
  const [voiceMuted, setVoiceMuted] = useState(false);
  const voiceRef = useRef(null);
  const voiceTurnRef = useRef(null);   // { chunker, spoken, filler, silenced, heardAt } for the running spoken turn
  const voiceHandlersRef = useRef({});
  const voiceHeardRef = useRef(null);  // when the user stopped talking, for the "replied in" label

  // Connect the account this chat runs on, which may not be the default one.
  const onConnect = () => (chatRuntime ? onOpenSettings?.("accounts", runtime === "api" ? null : runtime) : connectDefault?.());

  function rememberForChat(changes) {
    const id = conversationIdRef.current;
    if (!id) return;
    setChatSettings(old => {
      const next = { ...old, ...changes };
      writeChatSettings(id, next);
      return next;
    });
  }
  // Model changes apply to this chat and become the default for new chats.
  // Switching connection in a started chat opens a new chat on that connection.
  async function onChangeSettings(changes) {
    if (changes.runtime && chatRuntime && changes.runtime !== chatRuntime) {
      const ok = await changeGlobalSettings(changes);
      if (ok) (onNewChat || newChat)();
      return ok;
    }
    const own = Object.fromEntries(Object.entries(changes).filter(([key]) => CHAT_MODEL_KEYS.includes(key)));
    if (Object.keys(own).length) rememberForChat(own);
    return changeGlobalSettings(changes);
  }
  // Move this chat to another folder; new chats start there too.
  async function changeFolder(folder) {
    const id = conversationIdRef.current;
    try {
      if (id) {
        const result = await api(`/conversations/${id}/workspace`, { method: "PUT", body: { workspace: folder } });
        folder = result.workspace;
        if (conversationIdRef.current === id) setChatFolder(folder);
      }
      if (!(await changeGlobalSettings({ workspace: folder }))) return;
      const name = folder.split(/[\\/]/).filter(Boolean).pop() || folder;
      toast({ text: id && runtime !== "api" ? `Now working in ${name}. ${runtimeLabel(runtime)} continues there with this chat's earlier messages.`
        : `Now working in ${name}`, tone: "success", duration: 2400 });
    } catch (e) { toast({ text: e.message, tone: "error" }); }
  }
  async function browseFolder() {
    try {
      // The desktop window has a native dialog; in a browser tab, the local backend opens one.
      const folder = window.asrar?.chooseWorkspace
        ? await window.asrar.chooseWorkspace()
        : (await api("/connections/choose-folder", { method: "POST" }))?.path;
      if (folder) await changeFolder(folder);
    } catch (e) { toast({ text: e.message || "Could not open a folder picker", tone: "error" }); }
  }
  function onForceModelChange(value) {
    rememberForChat({ force_model: value });
    setGlobalForceModel(value);
  }
  const turnRuntime = useRef(runtime);
  const stickToBottom = useRef(true);
  const abortRef = useRef(null);
  const assistantRef = useRef(null); // index of the message being streamed
  const conversationIdRef = useRef(null); // mirrors conversationId for the stream loop
  const loadingRef = useRef(false); // mirrors loading for callbacks that outlive a render
  const scrollRef = useRef(null);
  const pageRef = useRef(null);
  const composerWrapRef = useRef(null);
  const composerRef = useRef(null);
  const [scroll, onToolbarScroll] = useScrollState();

  useLayoutEffect(() => {
    const element = scrollRef.current;
    if (stickToBottom.current && element) element.scrollTop = element.scrollHeight;
  }, [messages]);
  useEffect(() => () => { abortRef.current?.abort(); }, []);
  useEffect(() => { loadingRef.current = loading; }, [loading]);
  useEffect(() => {
    onStateChange?.(slotKey, { conversationId, busy: loading, waiting: pendingApprovals.length > 0 });
  }, [slotKey, conversationId, loading, pendingApprovals.length, onStateChange]);
  useEffect(() => { if (initialId) loadConversation(initialId); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const watchingRun = !!backgroundRun && !!conversationId && !loading;
  useEffect(() => {
    if (!watchingRun) return undefined;
    const id = conversationId;
    let stopped = false;
    // The last refresh (when the run ends) must still land, to show the final reply.
    async function refresh(last = false) {
      try {
        const data = await api(`/conversations/${id}`);
        if ((stopped && !last) || conversationIdRef.current !== id) return;
        const fresh = mapMessages(data.conversation?.messages);
        setMessages(old => (old.length === fresh.length && old[old.length - 1]?.content === fresh[fresh.length - 1]?.content ? old : fresh));
        const pendingData = await api(`/connections/api/pending?conversation_id=${encodeURIComponent(id)}`).catch(() => ({}));
        if ((!stopped || last) && conversationIdRef.current === id) {
          setPendingApprovals((pendingData.pending || []).map(event => ({ ...event, runtime: "api" })));
        }
      } catch { /* the backend may be restarting */ }
    }
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => { stopped = true; clearInterval(timer); refresh(true); };
  }, [watchingRun, conversationId, backgroundRun]); // eslint-disable-line react-hooks/exhaustive-deps

  // Keep the message list clear of the floating composer, whatever its height.
  // An empty chat has the box in its middle instead, so there is nothing to measure.
  const empty = messages.length === 0;
  useLayoutEffect(() => {
    const wrap = composerWrapRef.current;
    const page = pageRef.current;
    if (!wrap || !page) return;
    const observer = new ResizeObserver(() => {
      page.style.setProperty("--composer-h", `${wrap.offsetHeight}px`);
      if (stickToBottom.current && scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    });
    observer.observe(wrap);
    return () => observer.disconnect();
  }, [empty]);

  // The box moves from the middle to the bottom with the first message; keep typing in it.
  const wasEmpty = useRef(empty);
  useLayoutEffect(() => {
    if (wasEmpty.current !== empty && active && (document.activeElement === document.body || !document.activeElement)) composerRef.current?.focus();
    wasEmpty.current = empty;
  }, [empty, active]);

  const now = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

  async function loadConversation(id) {
    if (loading) return;
    try {
      const response = await fetch(`${API}/conversations/${id}`);
      if (!response.ok) return;
      const data = await response.json();
      const conversation = data.conversation;
      const mapped = mapMessages(conversation.messages);
      viewTransition(() => {
        setChatRuntime(conversation.runtime || "api");
        setChatSettings(readChatSettings(id));
        setChatFolder(conversation.workspace || null);
        stickToBottom.current = true;
        setAwayFromBottom(false);
        setContextFiles([]);
        setPendingApprovals([]);
        setMinimized(null);
        setStatusError("");
        setNotice("");
        setLastRestore(null);
        setConversationId(id);
        conversationIdRef.current = id;
        setMessages(mapped);
        setPlan(conversation.plan || []);
        setHasCheckpoints(false);
        setResumable(conversation.resumable || null);
      });
      if ((conversation.runtime || "api") === "api") {
        loadConversationExtras(id);
        // A soft stop (ran out of room) continues on its own; a crash or failure
        // waits for the Continue button. Let state settle first.
        if (conversation.resumable?.soft) {
          setTimeout(() => { if (conversationIdRef.current === id && !loadingRef.current) resume(); }, 60);
        }
      }
    } catch {
      // The conversation may have been deleted meanwhile.
    }
  }

  // Checkpoints (for the Restore buttons) and approvals still waiting in this chat.
  async function loadConversationExtras(id) {
    const [checkpointData, pendingData] = await Promise.all([
      api(`/conversations/${id}/checkpoints`).catch(() => ({})),
      api(`/connections/api/pending?conversation_id=${encodeURIComponent(id)}`).catch(() => ({})),
    ]);
    if (conversationIdRef.current !== id) return;
    const list = (checkpointData.checkpoints || []).filter(item => item.user_message_id != null);
    if (list.length) {
      setMessages(previous => {
        const next = [...previous];
        for (const item of list) {
          const userIndex = next.findIndex(m => m.role === "user" && m.id === item.user_message_id);
          if (userIndex < 0) continue;
          const answerIndex = next.findIndex((m, index) => index > userIndex && m.role === "assistant");
          if (answerIndex < 0 || next[answerIndex].checkpoint) continue;
          next[answerIndex] = { ...next[answerIndex], checkpoint: { id: item.id, label: item.label, restored: !!item.restored_at } };
        }
        return next;
      });
    }
    setHasCheckpoints(list.some(item => !item.restored_at));
    const waiting = pendingData.pending || [];
    if (waiting.length) setPendingApprovals(waiting.map(event => ({ ...event, runtime: "api" })));
  }

  function newChat() {
    if (loading) return;
    viewTransition(() => {
      setConversationId(null);
      conversationIdRef.current = null;
      setMessages([]);
      setPlan([]);
      setChatRuntime(null);
      setChatSettings({});
      setChatFolder(null);
      setPendingApprovals([]);
      setMinimized(null);
      setStatusError("");
      setNotice("");
      setResumable(null);
      setLastRestore(null);
      setHasCheckpoints(false);
      setInput("");
      setContextFiles([]);
      setAwayFromBottom(false);
      stickToBottom.current = true;
    }, "chat");
  }

  useImperativeHandle(ref, () => ({
    open: loadConversation,
    newChat,
    focusComposer: () => composerRef.current?.focus(),
  }));

  function updateAssistant(updater) {
    setMessages(previous => previous.map((m, i) => (i === assistantRef.current ? updater(m) : m)));
  }

  // While an API task runs, a message becomes a note the agent reads at its next step.
  // (A spoken message during a run arrives here as `spoken`.)
  async function steer(spoken) {
    const typedNote = typeof spoken !== "string";
    const text = (typedNote ? input : spoken).trim();
    const cid = conversationIdRef.current;
    if (!text || turnRuntime.current !== "api" || !cid) return;
    if (typedNote) setInput("");
    updateAssistant(m => ({ ...m, steers: [...(m.steers || []), { text, status: "queued" }] }));
    try {
      await api("/chat/steer", { method: "POST", body: { conversation_id: cid, message: text } });
    } catch (e) {
      updateAssistant(m => ({
        ...m,
        steers: (m.steers || []).filter(note => !(note.text === text && note.status === "queued")),
        notice: `Your note was not sent: ${e.message}`,
      }));
      if (typedNote) setInput(previous => previous || text);
    }
  }

  // Continue a task that stopped before it was done, reusing the work already saved.
  async function resume() {
    await send(undefined, { resume: true });
  }

  async function send(overrideText, overrides = {}) {
    const isResume = overrides.resume === true; // continue an unfinished task (api runtime only)
    const isVoice = overrides.voice === true;     // a spoken turn: short, speakable reply
    if (loading) { if (!isResume && typeof overrideText !== "string") await steer(); return; }
    if (isVoice && chatRuntime && chatRuntime !== "api") {
      setVoiceError(`This chat runs on ${runtimeLabel(chatRuntime)}. Voice mode uses Asrār's own models: start a new chat to talk.`);
      return;
    }
    const runtime = isVoice ? "api" : runtimeForChat;
    const typed = typeof overrideText !== "string";
    const files = typed && !isResume && !isVoice ? uploads.filter(item => item.status === "ready") : [];
    if (typed && uploads.some(item => item.status === "uploading")) return;
    let text = isResume ? "" : (typed ? input : overrideText).trim();
    if (files.length) text = `${text || "Please look at the attached files."}\n\n${ATTACHED_HEADING}\n${files.map(item => `- ${item.path}`).join("\n")}`;
    if (isResume ? (!preferences || !conversationIdRef.current) : (!text || !preferences)) return;
    if (runtime !== "api" && !connection?.connected) { onConnect?.(); return; }
    const usePlanMode = runtime === "api" && (overrides.planMode ?? planMode);
    if (!isResume) setLastPrompt(text);
    setResumable(null); // starting a turn clears the resume affordance
    setStatusError("");
    setNotice("");
    setLastRestore(null);
    turnRuntime.current = runtime;
    sentSettings.current = { ...Object.fromEntries(CHAT_MODEL_KEYS.map(key => [key, preferences?.[key] ?? null])), force_model: forceModel || null };
    stickToBottom.current = true;
    setAwayFromBottom(false);
    const attached = runtime !== "api" ? contextFiles : [];

    setPendingApprovals([]);
    setMinimized(null);

    const userMessage = isResume
      ? { role: "user", content: "", resume: true, time: now(), fresh: true }
      : { role: "user", content: text + (attached.length ? `\n\nContext: ${attached.join(", ")}` : ""), time: now(), fresh: true };
    setMessages(previous => {
      const next = [...previous, userMessage];
      assistantRef.current = next.length; // the placeholder lands at this index
      return next;
    });
    if (typed && !isResume) { setInput(""); if (files.length) clearUploads(); }
    voiceTurnRef.current = isVoice ? { chunker: new Chunker(), spoken: false, filler: false, silenced: false, heardAt: overrides.heardAt } : null;
    setLoading(true);
    setMessages(previous => [...previous, {
      role: "assistant", content: "", streaming: true, model: null, taskType: null, toolCalls: [], time: now(), fresh: true,
    }]);

    try {
      const controller = new AbortController();
      abortRef.current = controller;
      const response = await fetch(
        isResume ? `${API}/chat/${conversationIdRef.current}/resume` : `${API}/chat/stream`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(isResume ? {} : {
          message: text,
          conversation_id: conversationIdRef.current,
          force_model: (isVoice ? preferences?.voice_model || forceModel : forceModel) || null,
          voice: isVoice,
          runtime,
          codex_model: preferences?.codex_model || null,
          reasoning_effort: preferences?.reasoning_effort || null,
          context_files: attached,
          muse_model: preferences?.muse_model || null,
          muse_effort: preferences?.muse_effort || null,
          kimi_model: preferences?.kimi_model || null,
          claude_model: preferences?.claude_model || null,
          claude_effort: preferences?.claude_effort || null,
          plan_mode: usePlanMode,
        }),
        signal: controller.signal,
      });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(typeof detail.detail === "string" ? detail.detail : `Request failed (${response.status})`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let receivedDone = false;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop();

        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          let chunk;
          try { chunk = JSON.parse(line.slice(5).trim()); }
          catch { continue; }

          // Usage may come with terminal or token events as well as alone.
          if (chunk.usage) updateAssistant(m => ({ ...m, usage: chunk.usage }));

          // Notes that arrived after the agent's last step: hand them back.
          if (chunk.unsent_steering?.length) {
            const late = chunk.unsent_steering;
            updateAssistant(m => {
              const left = [...late];
              const steers = (m.steers || []).map(note => {
                const index = note.status === "queued" ? left.indexOf(note.text) : -1;
                if (index < 0) return note;
                left.splice(index, 1);
                return { ...note, status: "unsent" };
              });
              return { ...m, steers, notice: "Your note arrived after the agent's last step, so it was not delivered. It is back in the message box." };
            });
            setInput(previous => (previous.trim() ? previous : late.join("\n\n")));
          }

          if (chunk.conversation_id) {
            // The backend created or confirmed the conversation this turn belongs to.
            const isNew = conversationIdRef.current !== chunk.conversation_id;
            conversationIdRef.current = chunk.conversation_id;
            setConversationId(chunk.conversation_id);
            setChatRuntime(turnRuntime.current);
            if (chunk.workspace) setChatFolder(chunk.workspace);
            if (isNew) {
              // Pin the models this chat started with, so later default changes don't move it.
              const pinned = { ...sentSettings.current, ...readChatSettings(chunk.conversation_id) };
              writeChatSettings(chunk.conversation_id, pinned);
              setChatSettings(pinned);
              onConversationsChanged?.();
            }

          } else if (chunk.meta) {
            updateAssistant(m => ({
              ...m,
              model: { display_name: chunk.model, provider: chunk.provider || "auto" },
              taskType: chunk.task_type,
              sticky: !!chunk.sticky,
              classificationSource: chunk.classification_source || null,
              confidence: typeof chunk.confidence === "number" ? chunk.confidence : null,
              routingReason: chunk.reason || null,
              planMode: !!chunk.plan_mode,
              permissionMode: chunk.permission_mode || null,
              skillsLoaded: chunk.skills_loaded || [],
              timings: { routing_ms: chunk.routing_ms },
            }));

          } else if (chunk.plan) {
            setPlan(chunk.plan);

          } else if (chunk.steer) {
            // Queued notes reached the agent at this step.
            const delivered = [...(chunk.messages || [])];
            updateAssistant(m => ({
              ...m,
              steers: (m.steers || []).map(note => {
                const index = note.status === "queued" ? delivered.indexOf(note.text) : -1;
                if (index < 0) return note;
                delivered.splice(index, 1);
                return { ...note, status: "delivered" };
              }),
            }));

          } else if (chunk.checkpoint && typeof chunk.checkpoint === "object" && !chunk.done) {
            // Workspace snapshot taken before this turn's first change.
            updateAssistant(m => ({ ...m, checkpoint: { id: chunk.checkpoint.id, label: chunk.checkpoint.label, restored: false } }));
            setHasCheckpoints(true);

          } else if (typeof chunk.reasoning === "string") {
            updateAssistant(m => ({ ...m, reasoning: ((m.reasoning || "") + chunk.reasoning).slice(-20000) }));

          } else if (chunk.notice) {
            updateAssistant(m => ({ ...m, notice: chunk.notice }));

          } else if (chunk.codex_diff !== undefined) {
            updateAssistant(m => ({ ...m, diffs: [{ path: "Workspace changes", diff: chunk.codex_diff }] }));

          } else if (chunk.question_required) {
            if (voiceTurnRef.current) voiceSpeak([chunk.kind === "approval" || chunk.kind === "handoff"
              ? "I need you to check something on screen before I go on." : "I have a question for you on screen."]);
            setPendingApprovals(previous => [...previous, {
              action_id: chunk.action_id, questions: chunk.questions, runtime: chunk.runtime || "codex",
              kind: chunk.kind || "question", tool: chunk.tool, summary: chunk.summary, detail: chunk.detail, reason: chunk.reason,
            }]);

          } else if (chunk.approval_resolved) {
            setPendingApprovals(previous => previous.filter(action => action.action_id !== chunk.action_id));

          } else if (chunk.timing) {
            updateAssistant(m => ({ ...m, timings: chunk }));

          } else if (chunk.token) {
            updateAssistant(m => ({ ...m, content: m.content + chunk.token, nudging: false }));
            voiceSpeak(voiceTurnRef.current?.chunker.feed(chunk.token));

          } else if (chunk.tool_start) {
            voiceFiller(chunk.tool_start, chunk.args);
            updateAssistant(m => ({
              ...m,
              nudging: false,
              toolCalls: [...(m.toolCalls || []), { id: chunk.tool_call_id, name: chunk.tool_start, args: chunk.args || {}, result: null }],
            }));
            // The plan tool's arguments are the new plan: show it straight away.
            if (chunk.tool_start === "update_plan" && Array.isArray(chunk.args?.items)) setPlan(chunk.args.items);

          } else if (chunk.tool_result) {
            if (["register_model", "configure_model", "test_model"].includes(chunk.tool_result)) onModelsChanged?.();
            updateAssistant(m => {
              const calls = [...(m.toolCalls || [])];
              const index = calls.findIndex(call => (chunk.tool_call_id
                ? call.id === chunk.tool_call_id
                : call.name === chunk.tool_result && call.result == null));
              if (index >= 0) calls[index] = { ...calls[index], result: chunk.preview, success: chunk.success };
              return { ...m, toolCalls: calls };
            });

          } else if (chunk.diff) {
            // A write or edit changed an existing file: show exactly what changed.
            updateAssistant(m => ({ ...m, diffs: [...(m.diffs || []), { path: chunk.path, diff: chunk.unified_diff }] }));

          } else if (chunk.attachment) {
            // A file Asrār is sending the user: show a download card.
            updateAssistant(m => ({ ...m, attachments: [...(m.attachments || []), chunk.attachment] }));

          } else if (chunk.nudge) {
            // The agent left code unverified and is going back to check its work.
            updateAssistant(m => ({ ...m, nudging: true, nudgeFiles: chunk.files || [] }));

          } else if (chunk.done) {
            receivedDone = true;
            voiceFinish(chunk.response);
            setContextFiles([]);
            // The engine drops its unanswered approvals when a turn ends.
            setPendingApprovals(previous => (turnRuntime.current !== "api" ? [] : previous.filter(item => item.kind !== "approval")));
            updateAssistant(m => ({
              ...m,
              streaming: false,
              nudging: false,
              content: chunk.response ?? m.content,
              timings: chunk.timings || m.timings,
              usage: chunk.usage || m.usage,
              model: chunk.model_used ? { display_name: chunk.model_used, provider: m.model?.provider || "auto" } : m.model,
              taskType: chunk.task_type || m.taskType,
              routingReason: chunk.routing_reason || m.routingReason,
            }));

          } else if (chunk.error) {
            receivedDone = true;
            if (voiceTurnRef.current) { voiceTurnRef.current.chunker.flush(); voiceSpeak(["Sorry, that didn't work. The details are in the chat."]); }
            setStatusError(chunk.error);
            setPendingApprovals(previous => previous.filter(item => item.kind !== "approval"));
            updateAssistant(m => ({ ...m, content: `${m.content}\n\n⚠️ Error: ${chunk.error}`, streaming: false, nudging: false }));
          }
        }
      }

      if (!receivedDone && !controller.signal.aborted) {
        updateAssistant(m => ({ ...m, streaming: false, notice: m.notice || "The response ended before completion. Check the connection before retrying." }));
      }

      // Refresh the sidebar and the plan from the backend's record.
      onConversationsChanged?.();
      if (conversationIdRef.current) {
        try {
          const planResponse = await fetch(`${API}/conversations/${conversationIdRef.current}/plan`);
          const planData = await planResponse.json();
          if (planData.plan) setPlan(planData.plan);
        } catch { /* keep the plan we have */ }
      }
    } catch (e) {
      if (e.name !== "AbortError") {
        updateAssistant(m => ({ ...m, content: m.content || `Could not complete this task: ${e.message}`, streaming: false }));
        setStatusError(e.message);
      }
    } finally {
      voiceTurnRef.current = null;
      setLoading(false);
      abortRef.current = null;
      updateAssistant(m => ({ ...m, streaming: false }));
    }
  }

  async function answerQuestions(answers) {
    const action = pendingApprovals[0];
    if (!action || decisionBusy) return;
    setDecisionBusy(true);
    try {
      await api(`/connections/${action.runtime}/answer`, { method: "POST", body: {
        conversation_id: conversationIdRef.current, action_id: action.action_id, answers,
      } });
      setPendingApprovals(previous => previous.filter(item => item.action_id !== action.action_id));
    } catch (e) { setStatusError(e.message); }
    finally { setDecisionBusy(false); }
  }

  function markRestored(checkpointId, restored = true) {
    setMessages(previous => previous.map(m => (m.checkpoint?.id === checkpointId ? { ...m, checkpoint: { ...m.checkpoint, restored } } : m)));
  }

  function showRestore(result) {
    markRestored(result.restored);
    setNotice(restoreSummary(result));
    setLastRestore(result.undo_checkpoint ? { checkpointId: result.restored, undoCheckpoint: result.undo_checkpoint } : null);
  }

  async function undoRestore() {
    const cid = conversationIdRef.current;
    if (!cid || !lastRestore || loading || restoreBusy) return;
    setRestoreBusy(true); setStatusError("");
    try {
      await api(`/conversations/${cid}/checkpoints/${lastRestore.undoCheckpoint}/restore`, { method: "POST" });
      markRestored(lastRestore.checkpointId, false);
      setHasCheckpoints(true);
      setLastRestore(null);
      setNotice("Restore undone: the files are back to how they were just before it.");
    } catch (e) { setStatusError(e.message); }
    finally { setRestoreBusy(false); }
  }

  async function restoreCheckpoint(checkpoint) {
    const cid = conversationIdRef.current;
    if (!cid || loading || restoreBusy) return;
    const ok = await confirm({
      title: "Restore files from before this turn?",
      message: "The workspace files go back to how they were before this turn. File changes made after it are undone too. You can undo the restore afterwards.",
      confirmLabel: "Restore files", icon: "arrow_uturn_left",
    });
    if (!ok) return;
    setRestoreBusy(true); setStatusError("");
    try { showRestore(await api(`/conversations/${cid}/checkpoints/${checkpoint.id}/restore`, { method: "POST" })); }
    catch (e) { setStatusError(e.message); }
    finally { setRestoreBusy(false); }
  }

  async function undoLastChange() {
    const cid = conversationIdRef.current;
    if (!cid || loading || restoreBusy) return;
    const ok = await confirm({
      title: "Undo the latest changes?",
      message: `The files ${agentName} changed in its latest turn in this chat go back to how they were. You can undo the restore afterwards.`,
      confirmLabel: "Undo changes", icon: "arrow_uturn_left",
    });
    if (!ok) return;
    setRestoreBusy(true); setStatusError("");
    try { showRestore(await api(`/conversations/${cid}/undo`, { method: "POST" })); }
    catch (e) {
      if (/nothing to undo/i.test(e.message)) { setHasCheckpoints(false); setNotice(`${e.message}.`); }
      else setStatusError(e.message);
    } finally { setRestoreBusy(false); }
  }

  function implementPlan() {
    setPlanMode(false);
    send("Implement the plan above. Follow it step by step and verify the result.", { planMode: false });
  }

  const actionsRef = useRef({});
  actionsRef.current = { restoreCheckpoint, implementPlan };
  const onRestore = useCallback(checkpoint => actionsRef.current.restoreCheckpoint(checkpoint), []);
  const onImplementPlan = useCallback(() => actionsRef.current.implementPlan(), []);

  async function stop() {
    if (turnRuntime.current !== "api" && conversationIdRef.current) {
      try { await api(`/connections/${turnRuntime.current}/stop`, { method: "POST", body: { conversation_id: conversationIdRef.current } }); }
      catch (e) { setStatusError(`Could not confirm stop: ${e.message}`); }
    }
    abortRef.current?.abort();
    voiceRef.current?.cancelSpeech();
    updateAssistant(m => ({ ...m, streaming: false }));
    setPendingApprovals([]);
  }

  // ------------------------------------------------------------ voice mode

  function voiceSpeak(chunks) {
    const turn = voiceTurnRef.current;
    const voice = voiceRef.current;
    if (!chunks?.length || !voice || (turn && turn.silenced)) return;
    for (const text of chunks) {
      voice.speak(text);
      setVoiceCaption(text);
    }
    if (turn) turn.spoken = true;
  }

  // Say something short when a slow step starts before the reply has said anything.
  function voiceFiller(tool, args) {
    const turn = voiceTurnRef.current;
    if (!turn || turn.spoken || turn.filler || turn.silenced) return;
    if (["discover_tools", "update_plan", "use_skill", "list_skills"].includes(tool)) return;
    turn.filler = true;
    const line = tool === "browser" || tool === "browser_action" ? "Opening that now."
      : tool === "web_search" || tool === "fetch_page" ? "Let me look that up."
      : tool === "request_details" ? "I need a few details from you."
      : "On it.";
    voiceRef.current?.speak(line);
    setVoiceCaption(line);
  }

  function voiceFinish(response) {
    const turn = voiceTurnRef.current;
    if (!turn) return;
    const rest = turn.chunker.flush();
    // Nothing was streamed (some providers send the whole reply at the end).
    if (!turn.spoken && !rest.length && response) {
      const whole = new Chunker();
      voiceSpeak([...whole.feed(response), ...whole.flush()]);
    } else voiceSpeak(rest);
  }

  async function toggleVoice() {
    if (voiceRef.current) {
      voiceRef.current.stop();
      voiceRef.current = null;
      setVoiceOn(false);
      setVoiceState("off");
      return;
    }
    setVoiceError("");
    setVoiceCaption("");
    setVoiceLatency("");
    setVoiceMuted(false);
    const client = new VoiceClient({
      onState: state => setVoiceState(state),
      onLevel: level => setVoiceLevel(level),
      onError: message => setVoiceError(message),
      onSpeechStart: (...args) => voiceHandlersRef.current.speechStart?.(...args),
      onTranscript: (...args) => voiceHandlersRef.current.transcript?.(...args),
      onTiming: timing => voiceHandlersRef.current.timing?.(timing),
      onReady: info => { if (!info.ready) setVoiceError(info.stt?.message || info.tts?.message || "Voice is not fully set up."); },
    });
    voiceRef.current = client;
    setVoiceOn(true);
    try {
      await client.start();
    } catch (error) {
      setVoiceError(error.message);
      client.stop();
      voiceRef.current = null;
      setVoiceOn(false);
    }
  }

  // Handlers read fresh state each render (the client keeps one set of callbacks).
  voiceHandlersRef.current = {
    speechStart: () => {
      const voice = voiceRef.current;
      if (voice?.speaking && preferences?.voice_barge_in !== false) {
        voice.cancelSpeech();                       // barge-in: stop talking, listen
        if (voiceTurnRef.current) voiceTurnRef.current.silenced = true;
      }
      setVoiceError("");
    },
    transcript: (text, timings) => {
      const heard = (text || "").trim();
      if (!heard) return;
      setVoiceCaption(`“${heard}”`);
      setVoiceLatency("");
      const words = heard.toLowerCase().replace(/[^\p{L}\s']/gu, "").trim();
      if (/^(stop|wait|cancel|never ?mind|shut up|be quiet|hold on|pause)( please)?( asrar)?$/.test(words)) {
        voiceRef.current?.cancelSpeech();
        if (loadingRef.current) stop();
        return;
      }
      // When the user stopped talking: the server's pause detection plus its work.
      const heardAt = performance.now() - (timings.server_ms || 0) - 224;
      if (loadingRef.current) {
        if (turnRuntime.current === "api" && conversationIdRef.current) steer(heard);
        return;
      }
      voiceHeardRef.current = heardAt;
      sendRef.current?.(heard, { voice: true, heardAt });
    },
    timing: ({ first_audio }) => {
      // The reply may finish streaming before its audio arrives, so this
      // doesn't depend on the turn still running.
      const heardAt = voiceHeardRef.current;
      if (heardAt) {
        voiceHeardRef.current = null;
        setVoiceLatency(`${((first_audio - heardAt) / 1000).toFixed(1)} s`);
      }
    },
  };
  const sendRef = useRef(null);
  sendRef.current = send;

  // Voice belongs to the chat on screen; it ends when the chat is hidden or closed.
  useEffect(() => {
    if (!active && voiceRef.current) toggleVoice();
  }, [active]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => { voiceRef.current?.stop(); voiceRef.current = null; }, []);
  useEffect(() => {
    if (!active) return undefined;
    function onKeyDown(event) {
      if ((event.ctrlKey || event.metaKey) && !event.shiftKey && !event.altKey && event.key.toLowerCase() === "d") {
        event.preventDefault();
        toggleVoice();
      } else if (event.key === "Escape" && voiceRef.current?.speaking) {
        event.preventDefault();
        voiceRef.current.cancelSpeech();
        if (voiceTurnRef.current) voiceTurnRef.current.silenced = true;
      } else if (event.key === "Escape" && loading && !event.defaultPrevented
        && !document.querySelector('.sheet-layer[data-open="true"], .menu')) {
        // Esc interrupts the running task, as in Claude Code.
        event.preventDefault();
        stop();
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  });

  function onKey(event) {
    if (event.key === "ArrowUp" && !input && !loading && !event.shiftKey) {
      const previous = promptBefore(messages.length);
      if (previous) { event.preventDefault(); editPrompt(previous); }
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && (preferences?.enter_to_send || event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing) {
      event.preventDefault();
      send();
    }
  }

  function clearUploads() {
    setUploads(previous => { previous.forEach(item => item.preview && URL.revokeObjectURL(item.preview)); return []; });
  }

  function removeUpload(id) {
    setUploads(previous => previous.filter(item => {
      if (item.id === id && item.preview) URL.revokeObjectURL(item.preview);
      return item.id !== id;
    }));
  }

  function addUploads(fileList) {
    const room = MAX_UPLOADS - uploads.length;
    const files = Array.from(fileList || []).filter(file => file && file.size >= 0);
    if (!files.length) return;
    if (room <= 0) { setStatusError(`You can attach up to ${MAX_UPLOADS} files to one message.`); return; }
    if (files.length > room) setStatusError(`Only the first ${room} file${room === 1 ? "" : "s"} were added: up to ${MAX_UPLOADS} per message.`);
    files.slice(0, room).forEach(file => {
      const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      const name = file.name || (file.type.startsWith("image/") ? `pasted-image.${file.type.split("/")[1] || "png"}` : "file");
      const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : null;
      setUploads(previous => [...previous, { id, name, size: file.size, type: file.type, preview, status: "uploading" }]);
      const form = new FormData();
      form.append("file", file, name);
      fetch("/uploads", { method: "POST", body: form })
        .then(async response => {
          const data = await response.json().catch(() => ({}));
          if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Upload failed (${response.status})`);
          setUploads(previous => previous.map(item => item.id === id ? { ...item, ...data, status: "ready" } : item));
        })
        .catch(e => setUploads(previous => previous.map(item => item.id === id ? { ...item, status: "error", error: e.message } : item)));
    });
    composerRef.current?.focus();
  }

  // A new chat starts with the panel closed.
  useEffect(() => { setArtifact(null); }, [conversationId]);
  // When a turn ends with a new document or page, open the last one, as Claude does.
  useEffect(() => {
    if (wasLoading.current && !loading) {
      const last = messages[messages.length - 1];
      const found = last?.role === "assistant" ? messageArtifacts(last) : [];
      if (found.length) setArtifact(found[found.length - 1]);
    }
    wasLoading.current = loading;
  }, [loading]); // eslint-disable-line react-hooks/exhaustive-deps

  // Drag files anywhere over the chat to attach them.
  const dropHandlers = {
    onDragEnter(event) { if (!hasFiles(event)) return; event.preventDefault(); dragDepth.current += 1; setDragging(true); },
    onDragOver(event) { if (!hasFiles(event)) return; event.preventDefault(); event.dataTransfer.dropEffect = "copy"; },
    onDragLeave(event) { if (!hasFiles(event)) return; dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false); },
    onDrop(event) {
      if (!hasFiles(event)) return;
      event.preventDefault(); dragDepth.current = 0; setDragging(false);
      if (backgroundRun) return;
      addUploads(event.dataTransfer.files);
    },
  };

  // The text of the user's message before an answer, for Edit and Retry.
  function promptBefore(index) {
    for (let i = index - 1; i >= 0; i -= 1) {
      const m = messages[i];
      if (m.role === "user" && !m.steer && !m.resume && m.content) return m.content;
    }
    return "";
  }

  function editPrompt(text) {
    setInput(text.split(`\n\n${ATTACHED_HEADING}\n`)[0]);
    requestAnimationFrame(() => composerRef.current?.focus());
  }

  async function addContext() {
    if (window.asrar?.chooseContextFiles) {
      try {
        const files = await window.asrar.chooseContextFiles();
        setContextFiles(previous => [...new Set([...previous, ...files])].slice(0, 8));
      } catch (e) { setStatusError(e.message); }
    } else setShowContextInput(previous => !previous);
  }

  function exportConversation() {
    const content = messages.map(message => `## ${message.role === "user" ? "You" : agentName}\n\n${message.content}`).join("\n\n---\n\n");
    const url = URL.createObjectURL(new Blob([content], { type: "text/markdown;charset=utf-8" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `asrar-${conversationId || "chat"}.md`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function onScroll(event) {
    const element = event.currentTarget;
    const near = element.scrollHeight - element.scrollTop - element.clientHeight < 100;
    stickToBottom.current = near;
    setAwayFromBottom(!near);
    onToolbarScroll(event);
  }

  function pickSuggestion(prompt) {
    setInput(prompt);
    requestAnimationFrame(() => composerRef.current?.focus());
  }

  // Requests waiting for an answer. The last one shown stays in place while its sheet animates away.
  const current = pendingApprovals[0] || null;
  const lastShown = useRef(null);
  if (current) lastShown.current = current;
  const shown = current || lastShown.current;
  const isApproval = item => item?.kind === "approval";
  const approvalOpen = !!current && isApproval(current) && minimized !== current.action_id;
  const questionOpen = !!current && !isApproval(current) && !!current.questions && minimized !== current.action_id;

  const title = conversations.find(item => item.id === conversationId)?.title || "New chat";
  const showActivity = preferences?.show_activity !== false;
  const noteMode = loading && turnRuntime.current === "api";
  const needsAccount = !!preferences && runtime !== "api" && !connection?.connected;
  const placeholder = backgroundRun && !loading ? "A routine is working in this chat…" : loading ? (turnRuntime.current === "api" ? "Add a note for the running task…" : "Working…")
      : planMode && runtime === "api" ? "Describe what to plan. Nothing will be changed…" : `Message ${agentName}…`;
  // Under the box, beside the pickers: only while a task runs. Sending is the usual
  // Return (or Ctrl Return), so it needs no reminder.
  const hint = loading ? (noteMode ? `Notes reach ${agentName} between steps · Esc stops` : "Esc stops the run") : "";

  // The message box with its banners and pickers: in the middle of an empty
  // chat, under the conversation once it has messages.
  const composerBlock = <>
    <div className="composer-stack">
      <PlanCard items={plan} />
      {needsAccount && messages.length > 0 && (
        <div className="banner warning" role="status">
          <Icon name="person_crop_circle_badge_exclam" />
          <span className="banner-text">{runtimeLabel(runtime)} isn't connected.</span>
          <Button size="sm" variant="gray" onClick={() => onConnect?.()}>Connect</Button>
          <Button size="sm" onClick={() => onUseApi?.()}>Use API models</Button>
        </div>
      )}
      {backgroundRun && !loading && (
        <div className="banner info" role="status">
          {backgroundRun === "needs_you" ? <Icon name="hand_raised_fill" /> : <Spinner label="Running" />}
          <span className="banner-text">{backgroundRun === "needs_you"
            ? "This routine run is waiting for your approval."
            : "A routine is running in this chat. Its steps appear here as it works."}</span>
        </div>
      )}
      {notice && (
        <div className="banner info" role="status">
          <Icon name="info_circle_fill" />
          <span className="banner-text">{notice}</span>
          {lastRestore && <button type="button" className="link-btn" disabled={loading || restoreBusy} onClick={undoRestore}>Undo restore</button>}
          <button type="button" className="icon-btn sm" aria-label="Dismiss" onClick={() => { setNotice(""); setLastRestore(null); }}><Icon name="xmark" /></button>
        </div>
      )}
      {statusError && (!loading || pendingApprovals.length > 0) && (
        <div className="banner error" role="alert">
          <Icon name="exclamationmark_circle_fill" />
          <span className="banner-text">{statusError}</span>
          {lastPrompt && !loading && <button type="button" className="link-btn" onClick={() => { setInput(lastPrompt); setStatusError(""); composerRef.current?.focus(); }}>Edit and retry</button>}
          <button type="button" className="icon-btn sm" aria-label="Dismiss" onClick={() => setStatusError("")}><Icon name="xmark" /></button>
        </div>
      )}
      {resumable && !loading && runtime === "api" && (
        <div className="banner info" role="status">
          <Icon name="arrow_clockwise" />
          <span className="banner-text">{resumable.soft
            ? "This task stopped before it finished."
            : "This task didn't finish last time — its work was saved."}</span>
          <Button size="sm" onClick={() => resume()}>Continue where it left off</Button>
          <button type="button" className="icon-btn sm" aria-label="Dismiss" onClick={() => setResumable(null)}><Icon name="xmark" /></button>
        </div>
      )}
      {current && (isApproval(current) || current.questions) && (
        <WaitingCard pending={current} agentName={agentName} onReview={() => setMinimized(null)} />
      )}
      {voiceOn && (
        <VoiceBar state={voiceState} level={voiceLevel} caption={voiceCaption} working={loading} latency={voiceLatency}
          error={voiceError} muted={voiceMuted}
          onMute={() => { const next = !voiceMuted; setVoiceMuted(next); voiceRef.current?.setMuted(next); }}
          onStopSpeaking={() => { voiceRef.current?.cancelSpeech(); if (voiceTurnRef.current) voiceTurnRef.current.silenced = true; }}
          onClose={toggleVoice} />
      )}
      <Composer ref={composerRef} value={input} onChange={setInput} onKeyDown={onKey}
        onSend={() => send()} onStop={stop} onNote={() => send()} loading={loading} noteMode={noteMode}
        canSend={(!!input.trim() || uploads.some(item => item.status === "ready")) && !uploads.some(item => item.status === "uploading") && !!preferences && !backgroundRun}
        uploads={uploads} onAddUploads={addUploads} onRemoveUpload={removeUpload} uploadsLocked={loading || !!backgroundRun}
        placeholder={placeholder} label={`Message ${agentName}`}
        planAvailable={runtime === "api"} planMode={planMode} onTogglePlan={() => setPlanMode(value => !value)} planDisabled={loading}
        attachAvailable={runtime !== "api"} onAttach={addContext} attachDisabled={loading || contextFiles.length >= 8}
        contextFiles={runtime !== "api" ? contextFiles : []} contextLocked={loading}
        onRemoveContext={file => setContextFiles(previous => previous.filter(value => value !== file))}
        showContextInput={showContextInput && runtime !== "api"} contextPath={contextPath} onContextPath={setContextPath}
        contextFull={contextFiles.length >= 8}
        voiceAvailable={!!navigator.mediaDevices?.getUserMedia} voiceOn={voiceOn} onToggleVoice={toggleVoice}
        onAddContextPath={() => {
          setContextFiles(previous => [...new Set([...previous, contextPath.trim()])].slice(0, 8));
          setContextPath("");
          setShowContextInput(false);
        }} />
    </div>
    <ChatPickers workspace={chatFolder || preferences?.workspace} onChangeFolder={changeFolder} onBrowseFolder={browseFolder}
      runtime={runtime} preferences={preferences} models={models} forceModel={forceModel} onForceModelChange={onForceModelChange}
      catalogs={catalogs} connections={connections} busy={loading} onChangeSettings={onChangeSettings} onOpenSettings={onOpenSettings}
      onModelsChanged={onModelsChanged} note={hint} />
  </>;

  return (
    <div className={`page chat-page${artifact && !panelClosing ? " with-panel" : ""}${empty ? " is-empty" : ""}`} ref={pageRef} {...dropHandlers}
      style={artifact ? { "--panel-w": localStorage.getItem("asrar_panel_width") || undefined } : undefined}>
      {dragging && (
        <div className="drop-zone" aria-hidden="true">
          <div className="drop-card"><Icon name="paperclip" /><b>Drop files to attach</b><small>Up to {MAX_UPLOADS} files, 50 MB each</small></div>
        </div>
      )}
      <ChatToolbar title={title} scroll={scroll} busy={loading}
        canUndo={!!conversationId && hasCheckpoints} restoreBusy={restoreBusy} onUndo={undoLastChange}
        canExport={messages.length > 0} onExport={exportConversation} onNewChat={onNewChat || newChat}
        conversationId={conversationId} onDelete={onDeleteConversation} />

      <div className="scroll chat-scroll" ref={scrollRef} onScroll={onScroll}>
        {empty ? (
          <EmptyState onPick={pickSuggestion} userName={preferences?.user_name}
            onboarding={needsAccount ? { runtime, onConnect: () => onConnect?.(), onUseApi: () => onUseApi?.() } : null}>
            {composerBlock}
          </EmptyState>
        ) : (
          <div className="column" role="log" aria-label="Conversation" aria-live="off">
            {messages.map((m, i) => (m.role === "user"
              ? <UserMessage key={i} msg={m} fresh={m.fresh} onEdit={loading ? undefined : editPrompt} />
              : <AssistantMessage key={i} msg={m} agentName={agentName} showActivity={showActivity} fresh={m.fresh}
                onRestore={onRestore} restoreDisabled={loading || restoreBusy}
                onOpenArtifact={openArtifact} activeArtifact={artifact}
                onRetry={i === messages.length - 1 && !loading && !backgroundRun && promptBefore(i) ? () => send(promptBefore(i)) : undefined}
                onImplementPlan={i === messages.length - 1 && !loading && runtime === "api" ? onImplementPlan : undefined} />))}
          </div>
        )}
      </div>

      {awayFromBottom && messages.length > 0 && (
        <button type="button" className="jump" aria-label="Jump to latest" title="Jump to latest"
          onClick={() => { stickToBottom.current = true; scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" }); }}>
          <Icon name="arrow_down" />
        </button>
      )}

      {!empty && <div className="composer-wrap" ref={composerWrapRef}>{composerBlock}</div>}

      {artifact && <ArtifactPanel artifact={artifact} closing={panelClosing} onClose={closeArtifact} />}

      <ApprovalSheet pending={isApproval(shown) ? shown : null} open={active && approvalOpen} busy={decisionBusy}
        onAnswer={answerQuestions} onMinimize={() => setMinimized(current?.action_id ?? null)} />
      <QuestionSheet pending={shown && !isApproval(shown) && shown.questions ? shown : null} open={active && questionOpen} busy={decisionBusy}
        onAnswer={answerQuestions} onMinimize={() => setMinimized(current?.action_id ?? null)} />
    </div>
  );
});

export default Chat;
