import { waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { setupServer } from "msw/node";
import subscribeToInbox, { takeEvents } from "../../src/inbox/inboxStream";
import createSynapseAuth from "../../src/inbox/synapseAuth";

const STREAM =
  "https://synapse.test/v1/stream/tenants/listenbrainz/notifications";

const server = setupServer();
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => {
  server.resetHandlers();
  jest.restoreAllMocks();
});
afterAll(() => server.close());

// A stream that sends the given chunks and stays open.
const sse = (...chunks: string[]) =>
  new HttpResponse(
    new ReadableStream({
      start(controller) {
        chunks.forEach((c) => controller.enqueue(new TextEncoder().encode(c)));
      },
    })
  );

const settle = () =>
  new Promise((resolve) => {
    setTimeout(resolve, 50);
  });

describe("takeEvents", () => {
  it("names complete events and keeps the incomplete rest", () => {
    expect(takeEvents("event: inbox\ndata: {}\n\nevent: pi")).toEqual({
      events: ["inbox"],
      rest: "event: pi",
    });
  });

  it("joins an event split across reads", () => {
    const first = takeEvents("event: in");
    expect(first.events).toEqual([]);
    expect(takeEvents(`${first.rest}box\ndata: {}\n\n`).events).toEqual([
      "inbox",
    ]);
  });

  it("reads CRLF line endings, several events, and unnamed keep-alives", () => {
    expect(
      takeEvents(
        "event: ping\r\ndata: {}\r\n\r\n: keep-alive\n\nevent: inbox\n\n"
      ).events
    ).toEqual(["ping", "message", "inbox"]);
  });

  it("handles a CRLF blank line split between reads", () => {
    const first = takeEvents("event: inbox\r\n\r");
    expect(first.events).toEqual([]);
    expect(takeEvents(`${first.rest}\n`).events).toEqual(["inbox"]);
  });
});

describe("subscribeToInbox", () => {
  beforeEach(() => jest.spyOn(Math, "random").mockReturnValue(0));

  const auth = (
    refresh: () => Promise<string | undefined> = async () => "t"
  ) => {
    let token = "old";
    return createSynapseAuth(
      () => token,
      async () => {
        const next = await refresh();
        if (next) token = next;
        return next;
      }
    );
  };

  it("calls onChange when it opens and on each inbox event, not on pings", async () => {
    server.use(
      http.get(STREAM, () =>
        sse("event: ping\ndata: {}\n\n", "event: inbox\r\ndata: {}\r\n\r\n")
      )
    );
    const onChange = jest.fn();
    const stop = subscribeToInbox(STREAM, auth(), onChange);

    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(2));
    await settle();
    expect(onChange).toHaveBeenCalledTimes(2);
    stop();
  });

  it("refreshes the token on a 401 and reconnects", async () => {
    const sent: Array<string | null> = [];
    server.use(
      http.get(STREAM, ({ request }) => {
        sent.push(request.headers.get("Authorization"));
        return sent.length === 1
          ? new HttpResponse(null, { status: 401 })
          : sse();
      })
    );
    const onChange = jest.fn();
    const stop = subscribeToInbox(
      STREAM,
      auth(async () => "new"),
      onChange
    );

    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
    expect(sent).toEqual(["Bearer old", "Bearer new"]);
    stop();
  });

  it("stops when the token can't be refreshed", async () => {
    let opened = 0;
    server.use(
      http.get(STREAM, () => {
        opened += 1;
        return new HttpResponse(null, { status: 401 });
      })
    );
    subscribeToInbox(
      STREAM,
      auth(async () => undefined),
      jest.fn()
    );
    await settle();
    expect(opened).toBe(1);
  });

  it("stops when the renewed token is refused too", async () => {
    let opened = 0;
    server.use(
      http.get(STREAM, () => {
        opened += 1;
        return new HttpResponse(null, { status: 401 });
      })
    );
    const refresh = jest.fn(async () => "new");
    subscribeToInbox(STREAM, auth(refresh), jest.fn());
    await settle();
    expect(opened).toBe(2);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it.each([403, 404])(
    "stops on a %i, which retrying can't fix",
    async (status) => {
      let opened = 0;
      server.use(
        http.get(STREAM, () => {
          opened += 1;
          return new HttpResponse(null, { status });
        })
      );
      const onChange = jest.fn();
      subscribeToInbox(STREAM, auth(), onChange);
      await settle();
      expect(opened).toBe(1);
      expect(onChange).not.toHaveBeenCalled();
    }
  );

  it("reconnects after a server error", async () => {
    let opened = 0;
    server.use(
      http.get(STREAM, () => {
        opened += 1;
        return opened === 1 ? new HttpResponse(null, { status: 503 }) : sse();
      })
    );
    const onChange = jest.fn();
    const stop = subscribeToInbox(STREAM, auth(), onChange);
    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));
    expect(opened).toBe(2);
    stop();
  });

  it("calls nothing after stop, not even a pending refetch", async () => {
    // Refetches wait up to 3 s; make this one wait long enough to stop first.
    jest.spyOn(Math, "random").mockReturnValue(0.5);
    server.use(http.get(STREAM, () => sse("event: inbox\n\n")));
    const onChange = jest.fn();
    const stop = subscribeToInbox(STREAM, auth(), onChange);
    await waitFor(() => expect(onChange).toHaveBeenCalledTimes(1));

    stop();
    await new Promise((resolve) => {
      setTimeout(resolve, 100);
    });
    expect(onChange).toHaveBeenCalledTimes(1);
  });
});
