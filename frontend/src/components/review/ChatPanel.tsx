"use client";

import { SendHorizontal, Sparkles } from "lucide-react";
import {
  useEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import {
  api,
  errorMessage,
  type ChatMessage,
  type ChatQuota,
  type ChatState,
} from "@/lib/api";
import { cn } from "@/lib/cn";
import { Button, Callout, Skeleton, Textarea } from "../ui";

const PRICING_URL = "https://caegis.club/in/pricing";

const SUGGESTIONS = [
  "Why did this review get its verdict?",
  "How do I fix the most serious finding?",
  "Write me a caption that meets the disclosure rules",
];

function quotaLine(q: ChatQuota): string | null {
  if (q.limit == null) return null;
  const left = Math.max(q.limit - q.used, 0);
  const where = q.trial ? "in your free trial" : "this billing cycle";
  return `${left} of ${q.limit} questions left ${where}`;
}

/** "Ask Caegis": questions about this review, answered from the review itself. */
export function ChatPanel({ analysisId }: { analysisId: string }) {
  const [state, setState] = useState<ChatState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const listRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const ctrl = new AbortController();
    api
      .chat(analysisId, ctrl.signal)
      .then(setState)
      .catch((e) => {
        if (!ctrl.signal.aborted) setLoadError(errorMessage(e));
      });
    return () => ctrl.abort();
  }, [analysisId]);

  const messages = state?.messages ?? [];
  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages.length, pending]);

  if (loadError)
    return (
      <Callout tone="danger" title="Could not load the chat">
        {loadError}
      </Callout>
    );
  if (!state) return <Skeleton className="h-64 w-full rounded-xl" />;
  if (!state.enabled)
    return (
      <Callout tone="info" title="Chat is not available">
        Ask Caegis isn’t set up on this deployment.
      </Callout>
    );
  if (!state.ready)
    return (
      <Callout tone="info" title="Not ready yet">
        You can ask about this review once it has finished.
      </Callout>
    );

  const outOfQuestions = state.limit != null && state.used >= state.limit;
  const quota = quotaLine(state);

  async function send(question: string) {
    const q = question.trim();
    if (!q || pending) return;
    setPending(q);
    setError(null);
    setDraft("");
    try {
      const res = await api.ask(analysisId, q);
      setState((s) =>
        s
          ? {
              ...s,
              used: res.used,
              limit: res.limit,
              trial: res.trial,
              resets_on: res.resets_on,
              messages: [...s.messages, ...res.messages],
            }
          : s,
      );
    } catch (e) {
      setError(errorMessage(e));
      setDraft(q);
    } finally {
      setPending(null);
      requestAnimationFrame(() =>
        document.getElementById(`chat-${analysisId}`)?.focus(),
      );
    }
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault();
    void send(draft);
  }

  function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      void send(draft);
    }
  }

  return (
    <div className="space-y-3">
      <div>
        <h2 className="flex items-center gap-2 text-[15px] font-semibold">
          <Sparkles className="size-4 text-accent" aria-hidden /> Ask about this
          review
        </h2>
        <p className="mt-1 text-sm text-ink-3">
          Answers come from this review: its transcript, on-screen text,
          caption, findings and the rules they cite.
        </p>
      </div>

      <div
        ref={listRef}
        role="log"
        aria-live="polite"
        aria-label="Conversation"
        className="scroll-thin max-h-[480px] space-y-3 overflow-y-auto rounded-xl border border-line bg-surface-2 p-3"
      >
        {messages.length === 0 && !pending && (
          <div className="space-y-2 p-1">
            <p className="text-sm text-ink-2">
              Try one of these, or ask your own question:
            </p>
            <div className="flex flex-wrap gap-2">
              {SUGGESTIONS.map((s) => (
                <Button
                  key={s}
                  size="sm"
                  className="h-auto min-h-7 py-1 text-left whitespace-normal"
                  onClick={() => void send(s)}
                  disabled={outOfQuestions}
                >
                  {s}
                </Button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <Bubble key={m.id} message={m} />
        ))}
        {pending && (
          <>
            <Bubble
              message={{
                id: "pending",
                role: "user",
                content: pending,
                created_at: "",
              }}
            />
            <div
              className="flex items-center gap-2 px-1 text-sm text-ink-3"
              role="status"
            >
              <span className="inline-flex gap-1" aria-hidden>
                <span className="size-1.5 animate-pulse rounded-full bg-ink-3" />
                <span className="size-1.5 animate-pulse rounded-full bg-ink-3 [animation-delay:150ms]" />
                <span className="size-1.5 animate-pulse rounded-full bg-ink-3 [animation-delay:300ms]" />
              </span>
              Reading the review…
            </div>
          </>
        )}
      </div>

      {error && <Callout tone="danger">{error}</Callout>}
      {outOfQuestions ? (
        <Callout
          tone="warning"
          title="You've used all your questions"
          action={
            state.trial ? (
              <a
                className="font-medium text-accent hover:underline"
                href={PRICING_URL}
              >
                See plans
              </a>
            ) : undefined
          }
        >
          {state.trial
            ? "Subscribe with the email you signed up with to keep asking."
            : `Your questions reset on ${state.resets_on ? new Date(state.resets_on).toLocaleDateString(undefined, { day: "numeric", month: "long" }) : "the next billing date"}.`}
        </Callout>
      ) : (
        <form onSubmit={onSubmit} className="space-y-2">
          <label htmlFor={`chat-${analysisId}`} className="sr-only">
            Your question
          </label>
          <Textarea
            id={`chat-${analysisId}`}
            rows={3}
            maxLength={2000}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Ask about a finding, the verdict, or how to fix something…"
            disabled={!!pending}
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-ink-3">
              {quota ? `${quota}. ` : ""}AI answers from this review, not legal
              advice.
            </p>
            <Button
              type="submit"
              variant="primary"
              size="sm"
              loading={!!pending}
              disabled={!draft.trim()}
              leadingIcon={<SendHorizontal />}
            >
              Ask
            </Button>
          </div>
        </form>
      )}
    </div>
  );
}

function Bubble({ message }: { message: ChatMessage }) {
  const mine = message.role === "user";
  return (
    <div className={cn("flex", mine ? "justify-end" : "justify-start")}>
      <div
        className={cn(
          "max-w-[88%] whitespace-pre-wrap break-words rounded-xl px-3 py-2 text-sm leading-relaxed",
          mine
            ? "bg-accent text-on-accent"
            : "border border-line bg-surface text-ink",
        )}
      >
        <span className="sr-only">{mine ? "You: " : "Caegis: "}</span>
        {message.content}
      </div>
    </div>
  );
}
