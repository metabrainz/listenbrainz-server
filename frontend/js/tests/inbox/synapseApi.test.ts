import { HttpResponse, http } from "msw";
import { setupServer } from "msw/node";
import createSynapseApi from "../../src/inbox/synapseApi";
import createSynapseAuth from "../../src/inbox/synapseAuth";

const SYNAPSE = "https://synapse.test";
const ROOT = `${SYNAPSE}/v1/me/tenants/listenbrainz/notifications`;

const server = setupServer();
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

const apiWith = (
  getToken: () => string | undefined,
  refreshToken: () => Promise<string | undefined> = async () => undefined
) => createSynapseApi(SYNAPSE, createSynapseAuth(getToken, refreshToken));

// Answers 401 unless the request carries the given token, recording what each sent.
function requireToken(path: string, token: string, body: object) {
  const sent: Array<string | null> = [];
  server.use(
    http.get(path, ({ request }) => {
      const auth = request.headers.get("Authorization");
      sent.push(auth);
      return auth === `Bearer ${token}`
        ? HttpResponse.json(body)
        : new HttpResponse(null, { status: 401 });
    })
  );
  return sent;
}

describe("createSynapseApi", () => {
  it("refreshes the token once on a 401 and retries", async () => {
    const sent = requireToken(`${ROOT}/unread-count`, "new", { count: 4 });
    const refresh = jest.fn(async () => "new");
    const api = apiWith(() => "old", refresh);

    await expect(api.unreadCount()).resolves.toBe(4);
    expect(refresh).toHaveBeenCalledTimes(1);
    expect(sent).toEqual(["Bearer old", "Bearer new"]);
  });

  it("refreshes once for requests that hit a 401 together", async () => {
    requireToken(`${ROOT}/unread-count`, "new", { count: 1 });
    requireToken(ROOT, "new", { notifications: [], unread_count: 1 });
    const refresh = jest.fn(async () => "new");
    const api = apiWith(() => "old", refresh);

    await Promise.all([api.unreadCount(), api.list(20), api.unreadCount()]);
    expect(refresh).toHaveBeenCalledTimes(1);
  });

  it("gives up on a 401 when no new token can be had", async () => {
    const sent = requireToken(`${ROOT}/unread-count`, "never", { count: 0 });
    const api = apiWith(() => "old");

    await expect(api.unreadCount()).rejects.toThrow("Synapse returned 401");
    expect(sent).toEqual(["Bearer old"]);
  });

  it("sends no Authorization header without a token", async () => {
    const sent = requireToken(`${ROOT}/unread-count`, "never", { count: 0 });
    const api = apiWith(() => undefined);

    await expect(api.unreadCount()).rejects.toThrow("Synapse returned 401");
    expect(sent).toEqual([null]);
  });

  it("throws when Synapse fails", async () => {
    server.use(
      http.post(
        `${ROOT}/read-all`,
        () => new HttpResponse(null, { status: 500 })
      )
    );
    await expect(apiWith(() => "t").markAllRead()).rejects.toThrow(
      "Synapse returned 500"
    );
  });

  it("lists with the filters and returns the inbox's unread count", async () => {
    const queries: string[] = [];
    server.use(
      http.get(ROOT, ({ request }) => {
        queries.push(new URL(request.url).search);
        return HttpResponse.json({ notifications: null, unread_count: 3 });
      })
    );
    const api = apiWith(() => "t");

    await expect(api.list(20)).resolves.toEqual({
      notifications: [],
      unreadCount: 3,
    });
    await api.list(5, { unreadOnly: true, eventType: "follow" });
    await api.list(5, { unreadOnly: false });
    expect(queries).toEqual([
      "?limit=20",
      "?limit=5&unread=true&event_type=follow",
      "?limit=5",
    ]);
  });

  it("marks read, dismisses one, and dismisses all on their routes", async () => {
    const calls: string[] = [];
    const record = (name: string) => () => {
      calls.push(name);
      return new HttpResponse(null, { status: 204 });
    };
    server.use(
      http.post(`${ROOT}/7/read`, record("read 7")),
      http.delete(`${ROOT}/7`, record("dismiss 7")),
      http.post(`${ROOT}/dismiss-all`, record("dismiss all"))
    );
    const api = apiWith(() => "t");

    await api.markRead(7);
    await api.dismiss(7);
    await api.dismissAll();
    expect(calls).toEqual(["read 7", "dismiss 7", "dismiss all"]);
  });
});
