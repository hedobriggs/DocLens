"use client";

import {
  ChangeEvent,
  FormEvent,
  useRef,
  useState,
  useSyncExternalStore,
  useEffect,
} from "react";

import ReactMarkdown from "react-markdown";
import Link from "next/link";

type DocumentStatus = "uploading" | "queued" | "processing" | "ready" | "failed";

type Document = {
  id: string;
  name: string;
  status: DocumentStatus;
  stage: string;
  progress: number;
  error: string | null;
  size_bytes: number;
  expires_at?: string;
};

// Keep in step with DOCLENS_MAX_UPLOAD_MB / DOCLENS_MAX_PAGES on the backend.
const MAX_UPLOAD_MB = 100;
const MAX_PAGES = 2000;
const POLL_MS = 2000;

function isWorking(document: Document) {
  return document.status === "uploading" || document.status === "queued" || document.status === "processing";
}

function isDocument(value: unknown): value is Document {
  if (!value || typeof value !== "object") return false;
  const item = value as Record<string, unknown>;
  return typeof item.id === "string" && typeof item.name === "string" &&
    typeof item.status === "string" && Number.isInteger(item.progress);
}

function deleteDate(document: Document) {
  if (!document.expires_at) return null;
  const date = new Date(document.expires_at);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function statusText(document: Document) {
  switch (document.status) {
    case "ready": return "Ready";
    case "failed": return "Failed";
    case "uploading": return "Uploading";
    case "queued": return "Waiting to process";
    default: return `Processing · ${document.stage} · ${document.progress}%`;
  }
}

type Citation = {
  document_name: string;
  page_number: number;
  chunk_id: string;
};

type Message = {
  role: "user" | "assistant";
  content: string;
  citations?: Citation[];
};

const subscribeToClientReady = () => () => {};

export default function Dashboard() {
  const isClientReady = useSyncExternalStore(subscribeToClientReady, () => true, () => false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const askAbortRef = useRef<AbortController | null>(null);
  const uploadAbortRef = useRef<AbortController | null>(null);
  useEffect(() => () => uploadAbortRef.current?.abort(), []);

  const [documents, setDocuments] = useState<Document[]>([]);
  const [listError, setListError] = useState("");
  const [retention, setRetention] = useState({ days: 30, warningDays: 7 });
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState("");
  const [accountPanelOpen, setAccountPanelOpen] = useState(false);
  const [accountConfirmText, setAccountConfirmText] = useState("");
  const [isDeletingAccount, setIsDeletingAccount] = useState(false);
  const [accountError, setAccountError] = useState("");
  const [selectedDocument, setSelectedDocument] =
    useState<string | null>(null);

  const [isUploading, setIsUploading] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [pendingFilename, setPendingFilename] = useState<string | null>(null);
  const [uploadNotice, setUploadNotice] = useState("");

  const [question, setQuestion] = useState("");
  const [messages, setMessages] = useState<Message[]>([]);
  const [isAsking, setIsAsking] = useState(false);
  const [chatError, setChatError] = useState("");

  // Load this user's documents, and keep refreshing while any are processing.
  const anyWorking = documents.some(isWorking);
  useEffect(() => {
    let cancelled = false;
    async function load() {
      try {
        const response = await fetch("/api/documents", { cache: "no-store" });
        const data = await response.json();
        if (!response.ok || !Array.isArray(data?.documents)) throw new Error();
        if (!cancelled) {
          setDocuments(data.documents.filter(isDocument));
          if (Number.isInteger(data.retention_days) && Number.isInteger(data.warning_days)) {
            setRetention({ days: data.retention_days, warningDays: data.warning_days });
          }
          setListError("");
        }
      } catch {
        if (!cancelled) setListError("Could not load your documents. Retrying...");
      }
    }
    void load();
    if (!anyWorking) return () => { cancelled = true; };
    const timer = setInterval(load, POLL_MS);
    return () => { cancelled = true; clearInterval(timer); };
  }, [anyWorking]);

  // Delete one document everywhere (file, search index, list). Cannot be undone.
  async function deleteDocument(document: Document) {
    setDeletingId(document.id);
    setDeleteError("");
    try {
      const response = await fetch(`/api/documents/${encodeURIComponent(document.id)}`, { method: "DELETE" });
      if (response.status !== 204) {
        let detail = "The document could not be deleted. Try again.";
        try { detail = (await response.json()).detail || detail; } catch {}
        throw new Error(detail);
      }
      setDocuments((current) => current.filter((item) => item.id !== document.id));
      if (selectedDocument === document.name) setSelectedDocument(null);
      setUploadNotice(`${document.name} was deleted.`);
      setConfirmDeleteId(null);
    } catch (error) {
      setDeleteError(error instanceof Error ? error.message : "The document could not be deleted. Try again.");
    } finally {
      setDeletingId(null);
    }
  }

  // Delete every document and record for this user, then sign out.
  async function deleteAccount() {
    setIsDeletingAccount(true);
    setAccountError("");
    try {
      const response = await fetch("/api/account", { method: "DELETE" });
      if (response.status !== 204) {
        let detail = "Your data could not be deleted. Try again.";
        try { detail = (await response.json()).detail || detail; } catch {}
        throw new Error(detail);
      }
      window.location.replace("/");
    } catch (error) {
      setAccountError(error instanceof Error ? error.message : "Your data could not be deleted. Try again.");
      setIsDeletingAccount(false);
    }
  }

  const selected = documents.find((document) => document.name === selectedDocument);
  const selectedReady = selected?.status === "ready";

  // Open file picker
  function openFilePicker() {
    fileInputRef.current?.click();
  }

  // Deduplicate citations
  function getUniqueCitations(citations: Citation[] = []) {
    const seen = new Set<string>();

    return citations.filter((citation) => {
      const key =
        `${citation.document_name}-${citation.page_number}`;

      if (seen.has(key)) {
        return false;
      }

      seen.add(key);
      return true;
    });
  }

  // Upload and process PDF
  async function handleFileUpload(
    event: ChangeEvent<HTMLInputElement>
  ) {
    const file = event.target.files?.[0];

    if (!file || uploadAbortRef.current) return;
    setUploadNotice("");
    if (file.size > MAX_UPLOAD_MB * 1024 * 1024 || file.size === 0) {
      setUploadError(`PDF must contain 1 byte to ${MAX_UPLOAD_MB} MiB.`);
      event.target.value = "";
      return;
    }
    if (file.type !== "application/pdf") {
      setUploadError("Please choose a PDF file.");
      event.target.value = "";
      return;
    }

    setUploadError("");
    setUploadNotice("");
    setPendingFilename(file.name);
    setIsUploading(true);
    const controller = new AbortController();
    uploadAbortRef.current = controller;
    let timedOut = false;
    // Covers the file transfer only; processing continues in the background.
    const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 290000);

    try {
      const formData = new FormData();
      formData.append("file", file);
      const response = await fetch(
        "/api/documents/process",
        {
          method: "POST",
          body: formData,
          signal: controller.signal,
        }
      );

      let data;
      try { data = await response.json(); } catch { throw new Error("The document service returned an unreadable response."); }
      if (!data || typeof data !== "object") throw new Error("Invalid upload response.");

      if (!response.ok) {
        throw new Error(
          data.detail || "Document upload failed."
        );
      }

      if (!isDocument(data)) {
        throw new Error("The document service returned an invalid upload result.");
      }
      const queued: Document = data;

      setDocuments((currentDocuments) => [
        ...currentDocuments.filter((document) => document.id !== queued.id),
        queued,
      ].sort((left, right) => left.name.localeCompare(right.name)));

      setSelectedDocument(queued.name);
      setUploadNotice(`${queued.name} uploaded. Processing continues in the background; you can keep working.`);
    } catch (error) {
      if (controller.signal.aborted) {
        setUploadError(timedOut ? "Upload timed out. Check your connection and try again." : "Upload cancelled.");
      } else if (error instanceof Error) {
        setUploadError(error.message);
      } else {
        setUploadError("Document upload failed.");
      }
    } finally {
      clearTimeout(timeout);
      uploadAbortRef.current = null;
      setIsUploading(false);
      setPendingFilename(null);

      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  }

  // Ask question
  async function handleAsk(
    event: FormEvent<HTMLFormElement>
  ) {
    event.preventDefault();

    const cleanQuestion = question.trim();

    if (!cleanQuestion || isAsking) {
      return;
    }

    setChatError("");
    setQuestion("");

    const userMessage: Message = {
      role: "user",
      content: cleanQuestion,
    };

    setMessages((currentMessages) => [
      ...currentMessages,
      userMessage,
    ]);

    const controller = new AbortController();
    askAbortRef.current = controller;
    setIsAsking(true);

    try {
      const response = await fetch("/api/ask", {
        signal: controller.signal,
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          question: cleanQuestion,
          document_name: selectedDocument,
        }),
      });

      const data = await response.json();

      if (controller.signal.aborted) return;

      if (!response.ok) {
        throw new Error(
          data.detail ||
            "Could not answer the question."
        );
      }

      const assistantMessage: Message = {
        role: "assistant",
        content: data.answer,
        citations: data.citations,
      };

      setMessages((currentMessages) => [
        ...currentMessages,
        assistantMessage,
      ]);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof Error) {
        setChatError(error.message);
      } else {
        setChatError(
          "Could not answer the question."
        );
      }
    } finally {
      if (askAbortRef.current === controller) {
        askAbortRef.current = null;
        setIsAsking(false);
      }
    }
  }

  function handleStopGenerating() {
    askAbortRef.current?.abort();
    askAbortRef.current = null;
    setIsAsking(false);
    setChatError("");
  }

  return (
    <main className="doclens-dashboard legal-workspace min-h-screen bg-slate-950 text-white">

      {/* TOP NAVIGATION */}
      <header className="flex h-16 items-center justify-between border-b border-white/10 px-6">
        <div className="legal-brand flex items-baseline gap-2">
          <span className="text-xl font-semibold tracking-tight">
            DocLens
          </span>

          <span className="text-sm italic text-slate-400">
            by Hedobriggs
          </span>
        </div>

        <button
          type="button"
          onClick={async () => {
            try {
              const response = await fetch(
                "/api/auth/logout",
                {
                  method: "POST",
                  credentials: "same-origin",
                }
              );

              if (!response.ok) {
                throw new Error("Logout failed");
              }

              window.location.replace("/");
            } catch {
              alert(
                "Unable to log out. Please try again."
              );
            }
          }}
          className="rounded-lg border border-white/10 bg-white/5 px-4 py-2 text-sm text-slate-300 transition hover:bg-white/10"
        >
          Log out
        </button>
      </header>

      <div className="legal-shell flex h-[calc(100vh-4rem)]">

        {/* DOCUMENT SIDEBAR */}
        <aside aria-label="Document workspace" className="legal-sidebar hidden w-72 flex-col overflow-y-auto border-r border-white/10 bg-slate-950 p-4 md:flex">

          <input
            ref={fileInputRef}
            type="file"
            accept="application/pdf"
            onChange={handleFileUpload}
            className="hidden"
          />

          <div className="legal-upload mb-4">
            <p id="upload-limits" className="mb-2 text-xs leading-5 text-slate-300">
              Text-based PDFs · up to {MAX_UPLOAD_MB} MiB · {MAX_PAGES.toLocaleString("en-GB")} pages
            </p>
            <details className="mb-3 text-xs leading-5 text-slate-400">
              <summary className="cursor-pointer rounded">Text processing limits</summary>
              <p className="mt-1">Up to 10,000,000 extracted characters total, 100,000 per page and 15,000 text passages. Large files are processed in the background, with progress shown below. Scanned PDFs need OCR, which is not supported yet.</p>
            </details>
            <button
              type="button"
              onClick={openFilePicker}
              aria-describedby="upload-limits"
              disabled={!isClientReady || isUploading}
              className="w-full rounded-xl bg-blue-700 px-4 py-3 font-medium transition hover:bg-blue-600 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {isUploading
                ? "Uploading..."
                : "+ Upload PDF"}
            </button>

            <div role="status" aria-live="polite" aria-atomic="true" className="doclens-filename mt-2 text-sm text-slate-300">
              {isUploading ? (
                <>
                  <p className="break-words font-medium">{pendingFilename}</p>
                  <p className="mt-1 text-xs leading-5">Uploading. Processing starts as soon as the file arrives.</p>
                </>
              ) : uploadNotice}
            </div>
            {isUploading && (
              <button type="button" onClick={() => uploadAbortRef.current?.abort()}
                className="mt-3 w-full rounded-lg border border-slate-500 bg-slate-900 px-3 py-2 text-sm font-medium text-slate-200 transition hover:bg-slate-800">
                Cancel upload
              </button>
            )}
            {uploadError && (
              <p role="alert" className="mt-2 text-xs leading-5 text-red-300">
                {uploadError}
              </p>
            )}
          </div>

          <div className="mb-3 flex items-center justify-between">
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
              Choose a document
            </h2>

            <span className="text-xs text-slate-400">
              {documents.length}{" "}
              {documents.length === 1
                ? "file"
                : "files"}
            </span>
          </div>

          <p className="mb-2 text-xs leading-5 text-slate-400">Only you can see your documents. Select a ready one to set the chat’s search scope.</p>
          <p className="mb-2 text-xs leading-5 text-slate-400">
            Signing out keeps your documents. Documents unused for {retention.days} days are deleted
            automatically; we email you {retention.warningDays} days before.
          </p>
          {deleteError && (
            <p role="alert" className="mb-2 text-xs leading-5 text-red-300">{deleteError}</p>
          )}
          {listError && (
            <p role="alert" className="mb-2 text-xs leading-5 text-red-300">{listError}</p>
          )}
          <div className="space-y-2">
            {documents.length === 0 && (
              <p className="px-2 py-2 text-sm text-slate-400">
                No documents uploaded yet.
              </p>
            )}

            {documents.map((document) => {
              const isSelected =
                selectedDocument === document.name;

              const deletesOn = deleteDate(document);
              const confirming = confirmDeleteId === document.id;
              return (
                <div key={document.id} className="space-y-1">
                <button
                  type="button"
                  aria-pressed={isSelected}
                  title={document.name}
                  onClick={() =>
                    setSelectedDocument(document.name)
                  }
                  className={
                    isSelected
                      ? "w-full rounded-xl border border-blue-500/30 bg-blue-500/10 p-3 text-left"
                      : "w-full rounded-xl border border-transparent p-3 text-left transition hover:bg-white/5"
                  }
                >
                  <p className="doclens-filename text-sm font-medium text-slate-300">
                    {document.name}
                  </p>

                  <p className="doclens-filename mt-1 text-xs text-slate-400">
                    {statusText(document)}
                    {Number.isFinite(document.size_bytes) &&
                      ` · ${document.size_bytes >= 1024 * 1024 ? `${(document.size_bytes / (1024 * 1024)).toFixed(1)} MiB` : `${Math.max(1, Math.ceil(document.size_bytes / 1024))} KiB`}`}
                  </p>
                  {isWorking(document) && (
                    <div
                      role="progressbar"
                      aria-label={`Processing ${document.name}`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={document.progress}
                      className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-white/10"
                    >
                      <div className="h-full rounded-full bg-blue-500 transition-all" style={{ width: `${document.progress}%` }} />
                    </div>
                  )}
                  {document.status === "failed" && document.error && (
                    <p className="mt-1 text-xs leading-5 text-red-300">{document.error}</p>
                  )}
                </button>
                {!isWorking(document) && (
                  <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-3 text-xs leading-5 text-slate-400">
                    {deletesOn && <span>Deletes {deletesOn} if unused</span>}
                    {!confirming ? (
                      <button
                        type="button"
                        onClick={() => { setConfirmDeleteId(document.id); setDeleteError(""); }}
                        aria-label={`Delete ${document.name}`}
                        className="ml-auto rounded px-1 text-slate-300 underline underline-offset-2 hover:text-white"
                      >
                        Delete
                      </button>
                    ) : (
                      <span className="flex w-full flex-wrap items-center gap-2 pt-1">
                        <span className="text-slate-300">Delete permanently?</span>
                        <button
                          type="button"
                          disabled={deletingId === document.id}
                          onClick={() => deleteDocument(document)}
                          className="rounded border border-red-300 px-2 py-0.5 font-medium text-red-200 hover:bg-red-900/40 disabled:opacity-60"
                        >
                          {deletingId === document.id ? "Deleting..." : "Yes, delete"}
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="rounded border border-slate-500 px-2 py-0.5 text-slate-200 hover:bg-slate-800"
                        >
                          Cancel
                        </button>
                      </span>
                    )}
                  </div>
                )}
                </div>
              );
            })}
          </div>

          <div className="mt-auto space-y-2 border-t border-white/10 pt-4 text-xs leading-5 text-slate-400">
            <Link href="/privacy" className="block text-slate-300 underline underline-offset-2 hover:text-white">
              Privacy and your data
            </Link>
            {!accountPanelOpen ? (
              <button
                type="button"
                onClick={() => { setAccountPanelOpen(true); setAccountError(""); }}
                className="text-left text-slate-300 underline underline-offset-2 hover:text-white"
              >
                Delete my account and data
              </button>
            ) : (
              <div className="space-y-2 rounded-lg border border-red-300/40 p-3">
                <p className="text-slate-300">
                  This permanently deletes all your documents, files and records, then signs you
                  out. It cannot be undone.
                </p>
                <label className="block text-slate-300" htmlFor="confirm-account-delete">
                  Type DELETE to confirm
                </label>
                <input
                  id="confirm-account-delete"
                  value={accountConfirmText}
                  onChange={(event) => setAccountConfirmText(event.target.value)}
                  autoComplete="off"
                  className="w-full rounded border border-slate-500 bg-slate-900 px-2 py-1 text-sm text-white"
                />
                {accountError && <p role="alert" className="text-red-300">{accountError}</p>}
                <div className="flex gap-2">
                  <button
                    type="button"
                    disabled={accountConfirmText !== "DELETE" || isDeletingAccount}
                    onClick={deleteAccount}
                    className="rounded border border-red-300 px-2 py-1 font-medium text-red-200 hover:bg-red-900/40 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {isDeletingAccount ? "Deleting..." : "Delete everything"}
                  </button>
                  <button
                    type="button"
                    onClick={() => { setAccountPanelOpen(false); setAccountConfirmText(""); }}
                    className="rounded border border-slate-500 px-2 py-1 text-slate-200 hover:bg-slate-800"
                  >
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </div>
        </aside>

        {/* CHAT WORKSPACE */}
        <section aria-label="Document questions" className="legal-chat flex min-w-0 flex-1 flex-col">

          {/* CHAT TOOLBAR */}
          <div className="legal-toolbar flex items-center justify-between border-b border-white/10 px-5 py-3">
            <div className="min-w-0 flex-1">
              <h1 className="font-semibold">
                Document workspace
              </h1>

              <p className="doclens-filename mt-1 text-xs text-slate-400">
                {selectedDocument
                  ? `Searching ${selectedDocument}`
                  : "Ask questions grounded in your documents."}
              </p>
            </div>

            <p className="ml-4 shrink-0 text-xs text-slate-300">
              Search source: documents only
            </p>
          </div>

          {/* CONVERSATION */}
          <div className="legal-conversation flex-1 overflow-y-auto px-5 py-4">
            {messages.length === 0 ? (
              <div className="flex h-full items-center justify-center">
                <div className="legal-welcome max-w-xl text-center">
                  <div className="mx-auto mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-blue-500/10 text-xl text-blue-400">
                    D
                  </div>

                  <p className="legal-eyebrow">DOCUMENT INTELLIGENCE</p>
                  <h2 className="text-2xl font-semibold tracking-tight">
                    Clarity in every document.
                  </h2>

                  <p className="mt-2 leading-6 text-slate-400">
                    Upload a PDF, select it, and ask a
                    question. DocLens will retrieve relevant
                    information and generate an answer from
                    the document.
                  </p>
                </div>
              </div>
            ) : (
              <div className="legal-messages mx-auto max-w-4xl space-y-4">
                {messages.map((message, index) => {
                  const uniqueCitations =
                    getUniqueCitations(
                      message.citations
                    );

                  return (
                    <div
                      key={index}
                      className={
                        message.role === "user"
                          ? "flex justify-end"
                          : "flex justify-start"
                      }
                    >
                      <div
                        className={
                          message.role === "user"
                            ? "legal-question min-w-0 max-w-2xl rounded-2xl bg-blue-700 px-4 py-3 text-sm text-white"
                            : "legal-answer min-w-0 max-w-2xl rounded-2xl border border-white/10 bg-white/5 px-5 py-4 text-sm text-slate-200"
                        }
                      >
                        <p className="legal-message-label">{message.role === "user" ? "Your question" : "DocLens · Document analysis"}</p>
                        {/* MESSAGE CONTENT */}
                        {message.role === "assistant" ? (
                          <div className="space-y-3">
                            <ReactMarkdown
                              components={{
                                p: ({ children }) => (
                                  <p className="mb-3 leading-7 text-slate-200 last:mb-0">
                                    {children}
                                  </p>
                                ),
                                strong: ({ children }) => (
                                  <strong className="font-semibold text-white">
                                    {children}
                                  </strong>
                                ),
                                h1: ({ children }) => (
                                  <h1 className="mb-3 mt-5 text-lg font-semibold text-white first:mt-0">
                                    {children}
                                  </h1>
                                ),
                                h2: ({ children }) => (
                                  <h2 className="mb-2 mt-5 text-base font-semibold text-white first:mt-0">
                                    {children}
                                  </h2>
                                ),
                                h3: ({ children }) => (
                                  <h3 className="mb-2 mt-4 font-semibold text-white first:mt-0">
                                    {children}
                                  </h3>
                                ),
                                ul: ({ children }) => (
                                  <ul className="mb-4 ml-5 list-disc space-y-2 text-slate-200">
                                    {children}
                                  </ul>
                                ),
                                ol: ({ children }) => (
                                  <ol className="mb-4 ml-5 list-decimal space-y-2 text-slate-200">
                                    {children}
                                  </ol>
                                ),
                                li: ({ children }) => (
                                  <li className="pl-1 leading-6">
                                    {children}
                                  </li>
                                ),
                                code: ({ children }) => (
                                  <code className="rounded bg-black/30 px-1.5 py-0.5 text-xs text-blue-300">
                                    {children}
                                  </code>
                                ),
                              }}
                            >
                              {message.content}
                            </ReactMarkdown>
                          </div>
                        ) : (
                          <p className="leading-6">
                            {message.content}
                          </p>
                        )}

                        {/* SOURCES */}
                        {uniqueCitations.length > 0 && (
                          <div className="mt-5 border-t border-white/10 pt-4">
                            <p className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
                              Sources
                            </p>

                            <div className="flex flex-wrap gap-2">
                              {uniqueCitations.map(
                                (citation, citationIndex) => (
                                  <details
                                    key={`${citation.document_name}-${citation.page_number}-${citationIndex}`}
                                    className="legal-citation doclens-filename min-w-0 max-w-full rounded-lg border border-slate-500 bg-slate-900 px-3 py-2 text-xs text-slate-300"
                                  >
                                    <summary className="cursor-pointer rounded break-words leading-5">
                                      Show source reference: {" "}
                                    <span className="text-slate-300">
                                      {citation.document_name}
                                    </span>

                                    <span className="text-slate-400">
                                      {" · "}
                                    </span>

                                    <span>
                                      Page{" "}
                                      {citation.page_number}
                                    </span>
                                    </summary>
                                    <p className="mt-2 max-w-sm leading-5">
                                      Check page {citation.page_number} in your original copy of {citation.document_name}. Original-page viewing is not available in this chat.
                                    </p>
                                  </details>
                                )
                              )}
                            </div>
                          </div>
                        )}
                      </div>
                    </div>
                  );
                })}

                {/* LOADING */}
                {isAsking && (
                  <div className="flex justify-start">
                    <div className="rounded-2xl border border-white/10 bg-white/5 px-5 py-4 text-sm text-slate-400">
                      Searching documents and generating
                      answer...
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* QUESTION INPUT */}
          <div className="legal-composer border-t border-white/10 p-4">
            <form
              onSubmit={handleAsk}
              className="mx-auto flex max-w-4xl items-end gap-3 rounded-2xl border border-white/10 bg-white/5 p-3"
            >
              <textarea
                rows={1}
                aria-label="Question about the selected document"
                aria-describedby="gemini-disclosure"
                value={question}
                onChange={(event) =>
                  setQuestion(event.target.value)
                }
                placeholder={
                  selectedReady
                    ? "Ask about the selected document..."
                    : selectedDocument
                      ? "Waiting for this document to finish processing..."
                      : "Upload and select a document first..."
                }
                disabled={
                  !selectedReady || isAsking
                }
                className="max-h-40 min-h-11 flex-1 resize-none bg-transparent px-2 py-3 text-sm text-white outline-none placeholder:text-slate-400 disabled:cursor-not-allowed"
              />

              {isAsking && (
                <button
                  type="button"
                  onClick={handleStopGenerating}
                  className="flex h-11 shrink-0 items-center justify-center rounded-xl bg-red-700 px-5 font-semibold text-white transition hover:bg-red-600"
                  aria-label="Stop generating"
                >
                  Stop
                </button>
              )}

              <button
                type="submit"
                disabled={
                  !selectedReady ||
                  !question.trim() ||
                  isAsking
                }
                className="flex h-11 shrink-0 items-center justify-center rounded-xl bg-blue-700 px-5 font-semibold text-white transition hover:bg-blue-600 disabled:cursor-not-allowed disabled:opacity-40"
                aria-label="Send question"
              >
                Send
              </button>
            </form>

            {chatError && (
              <p role="alert" className="mt-2 text-center text-xs text-red-300">
                {chatError}
              </p>
            )}

            <p id="gemini-disclosure" className="mt-2 text-center text-xs leading-5 text-slate-300">
              Your questions and retrieved passages are sent to Google Gemini to generate answers. Verify answers against your original documents.
            </p>
          </div>
        </section>
      </div>
    </main>
  );
}
