import { useQuery } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useSearchParams } from "react-router-dom";
import {
  Card,
  ErrorBanner,
  PageTitle,
  Skeleton,
} from "../components/Card";
import { fetchJson, type ApiError } from "../lib/api";

type Thread = {
  webex_thread_id: string;
  person_email: string;
  last_text: string;
  last_ts: string;
  turn_count: number;
};

type Turn = {
  request_id: string;
  ts: string;
  user_text: string;
  bot_markdown: string | null;
  incoming_id: string;
  outgoing_id: string | null;
};

type MessagesResponse = {
  thread_id: string;
  person_email: string;
  turns: Turn[];
  oldest_id: string | null;
  has_more: boolean;
};

const PAGE_SIZE = 20;
const SCROLL_TOP_THRESHOLD_PX = 200;

export function ChatsPage() {
  const [params, setParams] = useSearchParams();
  const selectedThread = params.get("thread");

  return (
    <>
      <PageTitle
        title="Chats"
        hint="Webex-style chat history. Scroll up to load older."
      />
      <div className="grid grid-cols-1 md:grid-cols-[300px_1fr] gap-4 h-[calc(100vh-180px)]">
        <ThreadList
          selectedId={selectedThread}
          onSelect={(id) => setParams({ thread: id })}
        />
        {selectedThread ? (
          <MessagePane threadId={selectedThread} />
        ) : (
          <Card>
            <div className="text-sm text-ink-muted">
              Pick a thread from the left to view chat history.
            </div>
          </Card>
        )}
      </div>
    </>
  );
}

function ThreadList({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const threads = useQuery<{ threads: Thread[] }, ApiError>({
    queryKey: ["threads"],
    queryFn: () => fetchJson<{ threads: Thread[] }>("/api/chat/threads"),
    staleTime: 60_000,
  });
  return (
    <Card title="Threads" subtitle={`${threads.data?.threads.length ?? 0} conversations`}>
      <div className="overflow-y-auto max-h-[calc(100vh-260px)]">
        {threads.isLoading && <Skeleton className="h-24" />}
        {threads.isError && (
          <ErrorBanner code={threads.error.code} message={threads.error.message} />
        )}
        {threads.data && threads.data.threads.length === 0 && (
          <div className="text-sm text-ink-muted">No threads yet.</div>
        )}
        {threads.data && (
          <ul className="divide-y divide-border-subtle/40">
            {threads.data.threads.map((t) => (
              <li key={t.webex_thread_id}>
                <button
                  onClick={() => onSelect(t.webex_thread_id)}
                  className={`block w-full text-left py-2 px-2 -mx-2 rounded ${
                    selectedId === t.webex_thread_id
                      ? "bg-accent/10 text-accent"
                      : "hover:bg-bg-raised/60"
                  }`}
                >
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="font-mono text-xs text-ink-secondary truncate">
                      {t.person_email}
                    </span>
                    <span className="text-[10px] text-ink-muted shrink-0">
                      {t.turn_count}
                    </span>
                  </div>
                  <div className="text-xs text-ink-muted truncate mt-0.5">
                    {t.last_text}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  );
}

function MessagePane({ threadId }: { threadId: string }) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [oldestId, setOldestId] = useState<string | null>(null);
  const [hasMore, setHasMore] = useState(true);
  const [loading, setLoading] = useState(false);
  const [personEmail, setPersonEmail] = useState<string>("");
  const [error, setError] = useState<ApiError | null>(null);
  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const previousScrollHeight = useRef<number | null>(null);

  // Initial / on-thread-change load.
  useEffect(() => {
    setTurns([]);
    setOldestId(null);
    setHasMore(true);
    setError(null);
    let cancelled = false;
    (async () => {
      setLoading(true);
      try {
        const r = await fetchJson<MessagesResponse>(
          `/api/chat/threads/${encodeURIComponent(threadId)}/messages?count=${PAGE_SIZE}`,
        );
        if (cancelled) return;
        setTurns(r.turns);
        setOldestId(r.oldest_id);
        setHasMore(r.has_more);
        setPersonEmail(r.person_email);
      } catch (e) {
        if (!cancelled) setError(e as ApiError);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [threadId]);

  // Anchor to bottom on first render of a thread.
  useLayoutEffect(() => {
    if (!scrollerRef.current) return;
    if (turns.length > 0 && previousScrollHeight.current === null) {
      scrollerRef.current.scrollTop = scrollerRef.current.scrollHeight;
    }
  }, [turns]);

  // After prepending older turns, preserve the user's scroll position
  // (otherwise the viewport jumps to the new top).
  useLayoutEffect(() => {
    if (!scrollerRef.current || previousScrollHeight.current === null) return;
    const delta = scrollerRef.current.scrollHeight - previousScrollHeight.current;
    scrollerRef.current.scrollTop = delta;
    previousScrollHeight.current = null;
  }, [turns]);

  const loadOlder = useCallback(async () => {
    if (loading || !hasMore || !oldestId) return;
    if (!scrollerRef.current) return;
    setLoading(true);
    previousScrollHeight.current = scrollerRef.current.scrollHeight;
    try {
      const r = await fetchJson<MessagesResponse>(
        `/api/chat/threads/${encodeURIComponent(threadId)}/messages?count=${PAGE_SIZE}&before_id=${encodeURIComponent(oldestId)}`,
      );
      setTurns((prev) => [...r.turns, ...prev]);
      setOldestId(r.oldest_id);
      setHasMore(r.has_more);
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setLoading(false);
    }
  }, [hasMore, loading, oldestId, threadId]);

  const onScroll = useCallback(() => {
    if (!scrollerRef.current) return;
    if (scrollerRef.current.scrollTop < SCROLL_TOP_THRESHOLD_PX) {
      loadOlder();
    }
  }, [loadOlder]);

  const header = useMemo(
    () => (
      <div className="flex items-baseline justify-between mb-3">
        <div>
          <div className="text-sm font-medium text-ink-primary">
            {personEmail || "—"}
          </div>
          <div className="text-xs text-ink-muted truncate font-mono">
            {threadId}
          </div>
        </div>
        <div className="text-xs text-ink-muted">{turns.length} loaded</div>
      </div>
    ),
    [personEmail, threadId, turns.length],
  );

  if (error) {
    return (
      <Card>
        {header}
        <ErrorBanner code={error.code} message={error.message} />
      </Card>
    );
  }

  return (
    <Card>
      {header}
      <div
        ref={scrollerRef}
        onScroll={onScroll}
        className="overflow-y-auto h-[calc(100vh-280px)] pr-2 space-y-3"
      >
        {!hasMore && turns.length > 0 && (
          <div className="text-center text-xs text-ink-muted py-3 border-b border-border-subtle/30">
            ↑ Beginning of conversation
          </div>
        )}
        {loading && hasMore && (
          <div className="text-center text-xs text-ink-muted py-2">
            Loading older…
          </div>
        )}
        {turns.map((t) => (
          <TurnBlock key={t.incoming_id} turn={t} />
        ))}
        {turns.length === 0 && !loading && (
          <div className="text-sm text-ink-muted text-center py-12">
            No messages.
          </div>
        )}
      </div>
    </Card>
  );
}

function TurnBlock({ turn }: { turn: Turn }) {
  return (
    <div className="space-y-2">
      <UserBubble text={turn.user_text} ts={turn.ts} requestId={turn.request_id} />
      {turn.bot_markdown !== null && <BotBubble markdown={turn.bot_markdown} />}
      {turn.bot_markdown === null && (
        <div className="text-xs text-ink-muted italic">
          (no reply emitted yet)
        </div>
      )}
    </div>
  );
}

function UserBubble({
  text,
  ts,
  requestId,
}: {
  text: string;
  ts: string;
  requestId: string;
}) {
  return (
    <div className="max-w-[75%]">
      <div className="text-[10px] text-ink-muted mb-1 font-mono">
        {new Date(ts).toLocaleString()} · {requestId.slice(0, 12)}…
      </div>
      <div
        className="text-sm whitespace-pre-wrap"
        style={{
          padding: "10px 12px",
          borderRadius: 10,
          border: "1px solid var(--hairline)",
          background: "var(--surface-2)",
          color: "var(--text)",
        }}
      >
        {text}
      </div>
    </div>
  );
}

function BotBubble({ markdown }: { markdown: string }) {
  return (
    <div className="ml-auto max-w-[75%]">
      <div className="text-[10px] mb-1 text-right eyebrow" style={{ color: "var(--accent)" }}>
        bot
      </div>
      <div
        className="text-sm whitespace-pre-wrap"
        title="bot reply"
        style={{
          padding: "10px 12px",
          borderRadius: 10,
          border: "1px solid var(--accent-line)",
          background: "var(--accent-soft)",
          color: "var(--text-body)",
        }}
      >
        {markdown}
      </div>
    </div>
  );
}
