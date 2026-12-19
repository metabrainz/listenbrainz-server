import { SynapseAuth, setAuthorization } from "./synapseAuth";

// Synapse pings every 25 s, so silence this long means a dead connection,
// e.g. after the laptop slept.
const SILENCE_MS = 60_000;
const FIRST_RETRY_MS = 5_000;
const MAX_RETRY_MS = 60_000;
// Users notified together refetch at random moments within this window.
const REFETCH_SPREAD_MS = 3_000;

const EVENT_END = /\r?\n\r?\n/;

// A proxy may have rewritten \n to \r\n.
export function takeEvents(buffer: string): { events: string[]; rest: string } {
  const events: string[] = [];
  let rest = buffer;
  let end = EVENT_END.exec(rest);
  while (end) {
    const block = rest.slice(0, end.index);
    rest = rest.slice(end.index + end[0].length);
    events.push(/^event: ?(.*?)\r?$/m.exec(block)?.[1] ?? "message");
    end = EVENT_END.exec(rest);
  }
  return { events, rest };
}

// The stream only signals a change; callers refetch what they show.
export default function subscribeToInbox(
  url: string,
  auth: SynapseAuth,
  onChange: () => void
): () => void {
  const timers = new Set<ReturnType<typeof setTimeout>>();
  const later = (run: () => void, ms: number) => {
    const timer = setTimeout(() => {
      timers.delete(timer);
      run();
    }, ms);
    timers.add(timer);
    return timer;
  };
  const cancel = (timer?: ReturnType<typeof setTimeout>) => {
    if (timer === undefined) return;
    clearTimeout(timer);
    timers.delete(timer);
  };

  let controller: AbortController | undefined;
  let watchdog: ReturnType<typeof setTimeout> | undefined;
  let stopped = false;
  let delay = FIRST_RETRY_MS;
  // Set while reconnecting with a token newer than the one Synapse refused.
  let tokenRenewed = false;

  const stop = () => {
    stopped = true;
    controller?.abort();
    timers.forEach(clearTimeout);
    timers.clear();
  };
  const alive = () => {
    cancel(watchdog);
    // eslint-disable-next-line @typescript-eslint/no-use-before-define
    watchdog = later(reconnect, SILENCE_MS);
  };
  // A random wait stops every user reconnecting at the same moment.
  const reconnect = () => {
    controller?.abort();
    cancel(watchdog);
    if (stopped) return;
    // eslint-disable-next-line @typescript-eslint/no-use-before-define
    later(open, Math.random() * delay);
    delay = Math.min(delay * 2, MAX_RETRY_MS);
  };

  async function read(body: ReadableStream<Uint8Array>) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      // eslint-disable-next-line no-await-in-loop
      const { value, done } = await reader.read();
      if (done) return;
      const { events, rest } = takeEvents(
        buffer + decoder.decode(value, { stream: true })
      );
      buffer = rest;
      if (events.length) alive();
      if (events.includes("inbox")) {
        later(onChange, Math.random() * REFETCH_SPREAD_MS);
      }
    }
  }

  async function open() {
    if (stopped) return;
    controller = new AbortController();
    alive();
    const sent = auth.header();
    try {
      const headers = new Headers();
      setAuthorization(headers, sent);
      const response = await fetch(url, {
        headers,
        signal: controller.signal,
      });
      if (response.status === 401) {
        // A renewed token refused too won't get better by refreshing again.
        // Another request may have renewed it already.
        if (
          tokenRenewed ||
          (sent === auth.header() && !(await auth.refresh()))
        ) {
          stop();
          return;
        }
        tokenRenewed = true;
        reconnect();
        return;
      }
      // Missing scope or unknown tenant: retrying can't fix these.
      if (response.status === 403 || response.status === 404) {
        stop();
        return;
      }
      if (!response.ok || !response.body) {
        reconnect();
        return;
      }
      delay = FIRST_RETRY_MS;
      tokenRenewed = false;
      alive();
      // Anything may have changed while the stream was closed.
      onChange();
      await read(response.body);
    } catch (error) {
      // Aborted by stop() or by a reconnect that is already scheduled.
      if ((error as Error).name === "AbortError") return;
    }
    // Synapse closes streams regularly.
    reconnect();
  }

  open();
  return stop;
}
