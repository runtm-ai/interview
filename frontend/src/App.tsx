import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ALLOWED_EXTENSIONS,
  api,
  ApiError,
  Chat,
  Doc,
  getStoredUser,
  getStoredWorkspace,
  MAX_UPLOAD_MB,
  Message,
  Report,
  SearchHit,
  storeUser,
  storeWorkspace,
  User,
  Workspace,
} from "./api";

const POLL_MS = 3000;

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** Re-runs `fn` every POLL_MS while the component is mounted (SPEC: polling, no websockets). */
function usePolling(fn: () => void, deps: unknown[]) {
  useEffect(() => {
    fn();
    const t = setInterval(fn, POLL_MS);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}

function Badge({ status }: { status: string }) {
  return <span className={`badge badge-${status}`}>{status}</span>;
}

function ErrorLine({ message }: { message: string | null }) {
  return message ? <p className="error">{message}</p> : null;
}

// --- login ------------------------------------------------------------------------

function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onLogin(await api.login(name.trim()));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <form onSubmit={submit} className="card">
        <h1>Collaborative Workspace</h1>
        <p className="muted">Stubbed login: pick any name. No password.</p>
        <input autoFocus placeholder="Your name" value={name} onChange={(e) => setName(e.target.value)} />
        <button disabled={busy || !name.trim()}>{busy ? "Signing in…" : "Continue"}</button>
        <ErrorLine message={error} />
      </form>
    </div>
  );
}

// --- documents --------------------------------------------------------------------

function Documents({ ws }: { ws: number }) {
  const [docs, setDocs] = useState<Doc[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  const load = useCallback(() => {
    api.documents(ws).then(
      (d) => {
        setDocs(d);
        setLoadError(null);
      },
      (e) => setLoadError(errorText(e)),
    );
  }, [ws]);
  usePolling(load, [load]);

  async function download(d: Doc) {
    setLoadError(null);
    try {
      await api.downloadDocument(d);
    } catch (err) {
      setLoadError(errorText(err));
    }
  }

  async function onFile(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;
    setUploadError(null);
    const ext = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    if (!ALLOWED_EXTENSIONS.includes(ext)) return setUploadError("Only PDF, PPTX, XLSX and XLS files are supported.");
    if (file.size > MAX_UPLOAD_MB * 1024 * 1024) return setUploadError(`File is larger than ${MAX_UPLOAD_MB} MB.`);
    setUploading(file.name);
    try {
      await api.upload(ws, file);
      load();
    } catch (err) {
      setUploadError(errorText(err));
    } finally {
      setUploading(null);
    }
  }

  return (
    <section className="panel">
      <header className="panel-head">
        <h2>Documents</h2>
        <button onClick={() => fileInput.current?.click()} disabled={!!uploading}>
          {uploading ? "Uploading…" : "Upload file"}
        </button>
        <input ref={fileInput} type="file" accept={ALLOWED_EXTENSIONS.join(",")} hidden onChange={onFile} />
      </header>
      <p className="muted small">One file at a time · PDF, PPTX, XLSX, XLS · max {MAX_UPLOAD_MB} MB · text only</p>
      {uploading && <p className="muted">Uploading {uploading}…</p>}
      <ErrorLine message={uploadError} />

      <ErrorLine message={loadError} />
      {docs === null ? (
        <p className="muted">Loading…</p>
      ) : docs.length === 0 ? (
        <p className="muted">No documents yet. Upload one to get started.</p>
      ) : (
        <ul className="list">
          {docs.map((d) => (
            <li key={d.id}>
              <div className="row spread">
                <strong className="truncate" title={d.filename}>
                  {d.filename}
                </strong>
                <Badge status={d.status} />
              </div>
              <div className="row spread">
                <span className="muted small">
                  {d.uploaded_by} · {(d.size / 1024).toFixed(0)} KB
                  {d.status === "ready" && d.text_length != null && ` · ${d.text_length.toLocaleString()} chars`}
                </span>
                <button className="link small" onClick={() => download(d)} title="Download the original file">
                  Download
                </button>
              </div>
              {d.error && <p className="error small">{d.error}</p>}
              {d.warning && <p className="warning small">{d.warning}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// --- search (its own section, separate from the document list) ----------------------

/** Wraps each case-insensitive occurrence of `term` in <mark>. */
function Highlight({ text, term }: { text: string; term: string }) {
  if (!term) return <>{text}</>;
  const escaped = term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const parts = text.split(new RegExp(`(${escaped})`, "gi"));
  return (
    <>
      {parts.map((part, i) => (i % 2 === 1 ? <mark key={i}>{part}</mark> : part))}
    </>
  );
}

function Search({ ws }: { ws: number }) {
  const [query, setQuery] = useState("");
  const [searched, setSearched] = useState(""); // the term the current results are for
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function search(e: FormEvent) {
    e.preventDefault();
    const term = query.trim();
    if (!term) return clear();
    setSearching(true);
    setError(null);
    try {
      setHits(await api.search(ws, term));
      setSearched(term);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setSearching(false);
    }
  }

  function clear() {
    setQuery("");
    setSearched("");
    setHits(null);
    setError(null);
  }

  return (
    <section className="panel search">
      <form onSubmit={search} className="row">
        <h2>Search documents</h2>
        <input
          placeholder="Find a word or phrase in the text of ready documents"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <button disabled={searching || !query.trim()}>{searching ? "Searching…" : "Search"}</button>
        {hits && (
          <button type="button" className="link" onClick={clear}>
            Clear
          </button>
        )}
      </form>
      <ErrorLine message={error} />
      {hits && (
        <>
          <p className="muted small">
            {hits.length === 0
              ? `No documents contain "${searched}".`
              : `${hits.length} document${hits.length === 1 ? " contains" : "s contain"} "${searched}"`}
          </p>
          {hits.length > 0 && (
            <div className="hits">
              {hits.map((h) => (
                <div key={h.doc_id} className="hit">
                  <strong className="truncate" title={h.filename}>
                    {h.filename}
                  </strong>
                  <p className="small">
                    <Highlight text={h.snippet} term={searched} />
                  </p>
                </div>
              ))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

// --- chat (private to the current user) ---------------------------------------------

function ChatPanel({ ws }: { ws: number }) {
  const [chats, setChats] = useState<Chat[]>([]);
  const [active, setActive] = useState<number | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const loadChats = useCallback(async () => {
    try {
      const list = await api.chats(ws);
      setChats(list);
      setActive((cur) => cur ?? list[0]?.id ?? null);
    } catch (err) {
      setError(errorText(err));
    }
  }, [ws]);

  useEffect(() => {
    setActive(null);
    setMessages([]);
    loadChats();
  }, [loadChats]);

  useEffect(() => {
    setNote(null);
    setError(null);
    if (active == null) {
      setMessages([]);
      return;
    }
    api.messages(active).then(setMessages, (e) => setError(errorText(e)));
  }, [active]);

  useEffect(() => {
    // Block body on purpose: newer Chrome returns a Promise from scrollIntoView, and an
    // effect must not return anything but a cleanup function.
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, pending]);

  async function newChat() {
    try {
      const c = await api.createChat(ws);
      setChats((cs) => [c, ...cs]);
      setActive(c.id);
    } catch (err) {
      setError(errorText(err));
    }
  }

  async function send(e: FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if (!text || pending) return;
    setError(null);
    setNote(null);
    let chatId = active;
    try {
      if (chatId == null) {
        const c = await api.createChat(ws);
        setChats((cs) => [c, ...cs]);
        setActive(c.id);
        chatId = c.id;
      }
      setPending(text);
      setInput("");
      const res = await api.send(chatId, text);
      setMessages((m) => [...m, ...res.messages]);
      if (res.documents_left_out.length)
        setNote(`Too much text to include everything. Left out: ${res.documents_left_out.join(", ")}`);
      else if (res.documents_used.length === 0) setNote("No ready documents in this workspace yet.");
      loadChats(); // first message renames the chat
    } catch (err) {
      setError(errorText(err));
      setInput(text); // nothing was saved, so let the user retry
    } finally {
      setPending(null);
    }
  }

  return (
    <section className="panel chat">
      <header className="panel-head">
        <h2>My chats</h2>
        <button onClick={newChat}>New chat</button>
      </header>
      <p className="muted small">Private to you · uses all ready documents in this workspace</p>
      {chats.length > 0 && (
        <select value={active ?? ""} onChange={(e) => setActive(Number(e.target.value))}>
          {chats.map((c) => (
            <option key={c.id} value={c.id}>
              {c.title}
            </option>
          ))}
        </select>
      )}
      <div className="messages">
        {messages.length === 0 && !pending && <p className="muted">Ask a question about the documents.</p>}
        {messages.map((m) => (
          <div key={m.id} className={`msg msg-${m.role}`}>
            {m.role === "assistant" ? (
              // Claude answers in Markdown. react-markdown doesn't render raw HTML by
              // default, so text from a document can't inject markup into the page.
              <div className="markdown">
                <Markdown remarkPlugins={[remarkGfm]}>{m.content}</Markdown>
              </div>
            ) : (
              m.content
            )}
          </div>
        ))}
        {pending && (
          <>
            <div className="msg msg-user">{pending}</div>
            <div className="msg msg-assistant muted">Thinking…</div>
          </>
        )}
        <div ref={bottom} />
      </div>
      {note && <p className="warning small">{note}</p>}
      <ErrorLine message={error} />
      <form onSubmit={send} className="row">
        <input
          placeholder="Ask about the documents…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={!!pending}
        />
        <button disabled={!!pending || !input.trim()}>Send</button>
      </form>
    </section>
  );
}

// --- reports ----------------------------------------------------------------------

function Reports({ ws }: { ws: number }) {
  const [reports, setReports] = useState<Report[] | null>(null);
  const [prompt, setPrompt] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api.reports(ws).then(setReports, (e) => setError(errorText(e)));
  }, [ws]);
  usePolling(load, [load]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.createReport(ws, prompt.trim());
      setPrompt("");
      load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  async function download(id: number) {
    try {
      await api.downloadReport(id);
    } catch (err) {
      setError(errorText(err));
    }
  }

  return (
    <section className="panel">
      <header className="panel-head">
        <h2>Reports</h2>
      </header>
      <p className="muted small">Shared with the workspace · PDF from all ready documents</p>
      <form onSubmit={submit} className="stack">
        <textarea
          rows={3}
          placeholder="e.g. Summarize the main risks and costs across these documents"
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
        />
        <button disabled={busy || !prompt.trim()}>{busy ? "Starting…" : "Generate report"}</button>
      </form>
      <ErrorLine message={error} />
      {reports === null ? (
        <p className="muted">Loading…</p>
      ) : reports.length === 0 ? (
        <p className="muted">No reports yet.</p>
      ) : (
        <ul className="list">
          {reports.map((r) => (
            <li key={r.id}>
              <div className="row spread">
                <span className="truncate" title={r.prompt}>
                  {r.prompt}
                </span>
                <Badge status={r.status} />
              </div>
              <div className="row spread">
                <span className="muted small">
                  {r.created_by} · {new Date(r.created_at).toLocaleString()}
                </span>
                {r.status === "done" && r.has_pdf ? (
                  <button className="link" onClick={() => download(r.id)}>
                    Download PDF
                  </button>
                ) : null}
              </div>
              {(r.status === "queued" || r.status === "running") && (
                <p className="muted small">Generating… this usually takes under a minute.</p>
              )}
              {r.error && <p className="error small">{r.error}</p>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

// --- members (read-only: anyone can join a workspace by opening it) ----------------

function Members({ ws }: { ws: number }) {
  const [members, setMembers] = useState<User[]>([]);
  useEffect(() => {
    api.members(ws).then(setMembers, () => setMembers([]));
  }, [ws]);
  return (
    <div className="members">
      <span className="muted small">Members: {members.map((m) => m.name).join(", ")}</span>
    </div>
  );
}

// --- workspace picker -------------------------------------------------------------

function WorkspacePicker({ user, onOpen }: { user: User; onOpen: (w: Workspace) => void }) {
  const [workspaces, setWorkspaces] = useState<Workspace[] | null>(null);
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.workspaces().then(setWorkspaces, (e) => setError(errorText(e)));
  }, []);

  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onOpen(await api.createWorkspace(newName.trim()));
    } catch (err) {
      setError(errorText(err));
      setBusy(false);
    }
  }

  return (
    <div className="picker">
      <h1>Choose a workspace</h1>
      <p className="muted">
        Hi {user.name}. All workspaces are open in this MVP. Opening one adds you as a member.
      </p>
      <ErrorLine message={error} />
      {workspaces === null ? (
        !error && <p className="muted">Loading workspaces…</p>
      ) : workspaces.length === 0 ? (
        <p className="muted">No workspaces yet. Create the first one below.</p>
      ) : (
        <div className="ws-grid">
          {workspaces.map((w) => (
            <button key={w.id} className="ws-card" onClick={() => onOpen(w)}>
              <strong className="truncate">{w.name}</strong>
              <span className="muted small">
                {w.member_count} member{w.member_count === 1 ? "" : "s"} · {w.document_count} document
                {w.document_count === 1 ? "" : "s"}
              </span>
              {w.is_member ? <span className="badge badge-ready">joined</span> : <span className="badge">open</span>}
            </button>
          ))}
        </div>
      )}
      <form onSubmit={create} className="row create-ws">
        <input placeholder="New workspace name" value={newName} onChange={(e) => setNewName(e.target.value)} />
        <button disabled={busy || !newName.trim()}>{busy ? "Creating…" : "Create workspace"}</button>
      </form>
    </div>
  );
}

// --- app shell --------------------------------------------------------------------

export default function App() {
  const [user, setUser] = useState<User | null>(getStoredUser);
  const [ws, setWs] = useState<{ id: number; name: string } | null>(null);
  const [restoring, setRestoring] = useState(() => getStoredUser() != null && getStoredWorkspace() != null);
  const [error, setError] = useState<string | null>(null);

  const logout = useCallback(() => {
    storeUser(null);
    storeWorkspace(null);
    setUser(null);
    setWs(null);
  }, []);

  // After a page refresh, reopen the workspace that was open (if it still exists).
  useEffect(() => {
    const saved = getStoredWorkspace();
    if (!user || saved == null) return setRestoring(false);
    api
      .workspaces()
      .then((list) => {
        const w = list.find((x) => x.id === saved);
        if (w) setWs({ id: w.id, name: w.name });
        else storeWorkspace(null);
      })
      .catch((err) => {
        if (err instanceof ApiError && err.status === 401) logout();
      })
      .finally(() => setRestoring(false));
    // Only on first load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function open(w: Workspace) {
    setError(null);
    try {
      await api.join(w.id);
      storeWorkspace(w.id);
      setWs({ id: w.id, name: w.name });
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) logout();
      else setError(errorText(err));
    }
  }

  function switchWorkspace() {
    storeWorkspace(null);
    setWs(null);
  }

  function login(u: User) {
    storeUser(u);
    setUser(u);
  }

  if (!user) return <Login onLogin={login} />;
  if (restoring) return <p className="muted pad">Loading…</p>;

  return (
    <div className="app">
      <header className="topbar">
        <strong>Collaborative Workspace</strong>
        {ws && (
          <>
            <span className="ws-name">{ws.name}</span>
            <button className="link" onClick={switchWorkspace}>
              Switch workspace
            </button>
          </>
        )}
        <span className="spacer" />
        <span>
          Signed in as <strong>{user.name}</strong>
        </span>
        <button className="link" onClick={logout}>
          Switch user
        </button>
      </header>
      <ErrorLine message={error} />

      {ws === null ? (
        <WorkspacePicker user={user} onOpen={open} />
      ) : (
        <main key={ws.id}>
          <Members ws={ws.id} />
          <Search ws={ws.id} />
          <div className="grid">
            <Documents ws={ws.id} />
            <ChatPanel ws={ws.id} />
            <Reports ws={ws.id} />
          </div>
        </main>
      )}
    </div>
  );
}
