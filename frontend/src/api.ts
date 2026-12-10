// Thin client for the backend API (SPEC §5). The stubbed login stores the user in
// localStorage and every request sends it as the X-User-Id header.

export type User = { id: number; name: string };
export type Workspace = {
  id: number;
  name: string;
  member_count: number;
  document_count: number;
  is_member: number;
};
export type DocStatus = "pending" | "processing" | "ready" | "failed";
export type Doc = {
  id: number;
  filename: string;
  size: number;
  status: DocStatus;
  error: string | null;
  warning: string | null;
  uploaded_by: string;
  text_length: number | null;
  created_at: string;
};
export type SearchHit = { doc_id: number; filename: string; snippet: string };
export type Chat = { id: number; title: string; created_at: string };
export type Message = { id: number; role: "user" | "assistant"; content: string; created_at: string };
export type SendResult = { messages: Message[]; documents_used: string[]; documents_left_out: string[] };
export type ReportStatus = "queued" | "running" | "done" | "failed";
export type Report = {
  id: number;
  prompt: string;
  status: ReportStatus;
  error: string | null;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  has_pdf: number;
};

const USER_KEY = "workspace.user";
const WS_KEY = "workspace.current";

// The open workspace survives a page refresh; logging out clears it.
export function getStoredWorkspace(): number | null {
  const v = Number(localStorage.getItem(WS_KEY));
  return Number.isInteger(v) && v > 0 ? v : null;
}
export function storeWorkspace(id: number | null) {
  if (id) localStorage.setItem(WS_KEY, String(id));
  else localStorage.removeItem(WS_KEY);
}

export function getStoredUser(): User | null {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) ?? "null");
  } catch {
    return null;
  }
}
export function storeUser(user: User | null) {
  if (user) localStorage.setItem(USER_KEY, JSON.stringify(user));
  else localStorage.removeItem(USER_KEY);
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  const user = getStoredUser();
  const headers = new Headers(init.headers);
  if (user) headers.set("X-User-Id", String(user.id));
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");

  let res: Response;
  try {
    res = await fetch(`/api${path}`, { ...init, headers });
  } catch {
    throw new ApiError(0, "Can't reach the server. Is the backend running?");
  }
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  return res;
}

const get = async <T>(path: string): Promise<T> => (await request(path)).json();
const post = async <T>(path: string, body: unknown): Promise<T> =>
  (await request(path, { method: "POST", body: body instanceof FormData ? body : JSON.stringify(body) })).json();

export const api = {
  login: (name: string) => post<User>("/login", { name }),
  workspaces: () => get<Workspace[]>("/workspaces"),
  createWorkspace: (name: string) => post<Workspace>("/workspaces", { name }),
  members: (ws: number) => get<User[]>(`/workspaces/${ws}/members`),
  join: (ws: number) => post<{ ok: boolean }>(`/workspaces/${ws}/join`, {}),

  documents: (ws: number) => get<Doc[]>(`/workspaces/${ws}/documents`),
  upload: (ws: number, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return post<Doc>(`/workspaces/${ws}/documents`, form);
  },
  search: (ws: number, q: string) => get<SearchHit[]>(`/workspaces/${ws}/search?q=${encodeURIComponent(q)}`),

  chats: (ws: number) => get<Chat[]>(`/workspaces/${ws}/chats`),
  createChat: (ws: number) => post<Chat>(`/workspaces/${ws}/chats`, {}),
  messages: (chat: number) => get<Message[]>(`/chats/${chat}/messages`),
  send: (chat: number, content: string) => post<SendResult>(`/chats/${chat}/messages`, { content }),

  reports: (ws: number) => get<Report[]>(`/workspaces/${ws}/reports`),
  createReport: (ws: number, prompt: string) => post<Report>(`/workspaces/${ws}/reports`, { prompt }),
  downloadReport: (id: number) => download(`/reports/${id}/pdf`, `report-${id}.pdf`),
  downloadDocument: (doc: Doc) => download(`/documents/${doc.id}/file`, doc.filename),
};

// A plain <a href> can't send the X-User-Id header, so fetch the file and save the blob.
async function download(path: string, filename: string) {
  const blob = await (await request(path)).blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export const MAX_UPLOAD_MB = 25;
export const ALLOWED_EXTENSIONS = [".pdf", ".pptx", ".xlsx", ".xls"];
