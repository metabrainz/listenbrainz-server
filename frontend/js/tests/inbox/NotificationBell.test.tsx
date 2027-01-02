import * as React from "react";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { HttpResponse, http } from "msw";
import { setupServer } from "msw/node";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router";
import NotificationBell from "../../src/inbox/NotificationBell";
import APIService from "../../src/utils/APIService";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

const SYNAPSE = "https://synapse.test";
const ROOT = `${SYNAPSE}/v1/me/tenants/listenbrainz/notifications`;
const actor = { username: "a_friend", url: "https://lb.test/user/a_friend" };

const notification = (id: number, event_type: string, payload: object) => ({
  id,
  event_id: id,
  event_type,
  payload,
  tenant_id: "listenbrainz",
  created_at: new Date().toISOString(),
  expires_at: new Date().toISOString(),
});

const STREAM = `${SYNAPSE}/v1/stream/tenants/listenbrainz/notifications`;

// Tests that don't need live updates get a stream that closes for good.
// A fresh cache per render, so tests don't share inbox data.
const withQueryClient = (ui: React.ReactElement) => (
  <QueryClientProvider
    client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
  >
    {ui}
  </QueryClientProvider>
);

const server = setupServer(
  http.get(STREAM, () => new HttpResponse(null, { status: 404 }))
);
beforeAll(() => server.listen({ onUnhandledRequest: "error" }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

function renderBell() {
  return renderWithProviders(withQueryClient(<NotificationBell />), {
    synapseUrl: SYNAPSE,
    musicbrainzAuth: {
      access_token: "token",
      refreshMBToken: jest.fn(async () => "new-token"),
    },
  });
}

describe("NotificationBell", () => {
  it("shows the unread count and the notifications, skipping unknown types", async () => {
    const read = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 2 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 2,
          notifications: [
            notification(1, "follow", { actor }),
            notification(2, "recording_pin", {
              actor,
              recording: {
                type: "recording",
                name: "A Song",
                artist_name: "A Band",
              },
            }),
            notification(3, "something_new", { actor }),
          ],
        })
      ),
      http.post(`${ROOT}/1/read`, () => {
        read();
        return new HttpResponse(null, { status: 204 });
      })
    );
    renderBell();

    const bell = await screen.findByRole("button", {
      name: "Notifications, 2 unread",
    });
    await userEvent.click(bell);

    expect(
      await screen.findByText(/started following you/)
    ).toBeInTheDocument();
    expect(screen.getByText("A Song")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /a_friend/ })).toHaveLength(2);

    await userEvent.click(screen.getByText(/started following you/));
    expect(read).toHaveBeenCalledTimes(1);
  });

  it("loads the list when the pointer nears the bell, so it opens without loading", async () => {
    const listed = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () => {
        listed();
        return HttpResponse.json({
          unread_count: 1,
          notifications: [notification(1, "follow", { actor })],
        });
      })
    );
    renderBell();
    const bell = await screen.findByRole("button", {
      name: "Notifications, 1 unread",
    });
    expect(listed).not.toHaveBeenCalled();

    // jsdom has no PointerEvent and lays nothing out, so the bell's centre is
    // at 0,0. A second move nearby doesn't ask again.
    const move = (clientX: number, clientY: number) =>
      document.dispatchEvent(
        new MouseEvent("pointermove", { clientX, clientY })
      );
    move(50, 50);
    move(60, 40);
    await waitFor(() => expect(listed).toHaveBeenCalledTimes(1));

    await userEvent.click(bell);
    expect(screen.queryByText("Loading…")).not.toBeInTheDocument();
    expect(screen.getByText(/started following you/)).toBeInTheDocument();
  });

  it("doesn't load the list for a pointer far from the bell", async () => {
    const listed = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () => {
        listed();
        return HttpResponse.json({ unread_count: 0, notifications: [] });
      })
    );
    renderBell();
    await screen.findByRole("button", { name: "Notifications, 0 unread" });

    document.dispatchEvent(
      new MouseEvent("pointermove", { clientX: 500, clientY: 400 })
    );
    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    expect(listed).not.toHaveBeenCalled();
  });

  it("is hidden when logged out", async () => {
    const count = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => {
        count();
        return HttpResponse.json({ count: 1 });
      })
    );
    renderWithProviders(withQueryClient(<NotificationBell />), {
      currentUser: {} as ListenBrainzUser,
      synapseUrl: SYNAPSE,
      musicbrainzAuth: { access_token: "token", refreshMBToken: jest.fn() },
    });

    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    expect(count).not.toHaveBeenCalled();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("is hidden when the token can't read the inbox", async () => {
    const count = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => {
        count();
        return new HttpResponse(null, { status: 403 });
      })
    );
    renderBell();

    await waitFor(() => expect(count).toHaveBeenCalled());
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  async function openBell(count = 2) {
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", {
        name: `Notifications, ${count} unread`,
      })
    );
  }

  it("keeps the page up when Synapse fails after load", async () => {
    const unhandled = jest.fn();
    process.on("unhandledRejection", unhandled);
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 2 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 2,
          notifications: [notification(1, "follow", { actor })],
        })
      ),
      http.post(`${ROOT}/read-all`, () => HttpResponse.error()),
      http.post(`${ROOT}/1/read`, () => HttpResponse.error())
    );
    await openBell();

    await userEvent.click(
      screen.getByRole("button", { name: "Mark all read" })
    );
    await userEvent.click(screen.getByText(/started following you/));
    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    process.off("unhandledRejection", unhandled);

    expect(unhandled).not.toHaveBeenCalled();
    expect(
      screen.getByText("Couldn't update notifications, try again later.")
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Notifications, 2 unread" })
    ).toBeInTheDocument();
  });

  it("says so when the list can't be loaded", async () => {
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 2 })),
      http.get(ROOT, () => new HttpResponse(null, { status: 503 }))
    );
    await openBell();

    expect(
      await screen.findByText("Couldn't load notifications, try again later.")
    ).toBeInTheDocument();
    expect(screen.queryByText("No notifications")).not.toBeInTheDocument();
  });

  it("takes the badge from the list when it is opened", async () => {
    let count = 2;
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count })),
      http.get(ROOT, () =>
        HttpResponse.json({ notifications: [], unread_count: count })
      )
    );
    renderBell();
    const bell = await screen.findByRole("button", {
      name: "Notifications, 2 unread",
    });
    count = 3;
    await userEvent.click(bell);

    expect(
      await screen.findByRole("button", { name: "Notifications, 3 unread" })
    ).toBeInTheDocument();
  });

  it("keeps links in a message clickable", async () => {
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 1,
          notifications: [
            notification(1, "notification", {
              actor,
              message: 'See <a href="https://lb.test/news">the news</a>',
            }),
          ],
        })
      )
    );
    await openBell(1);

    // The message's link must not sit inside a clickable item, which would swallow the click.
    await screen.findByRole("link", { name: "the news" });
    expect(screen.queryByRole("link", { name: /a_friend/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /a_friend/ })).toBeNull();
  });

  it("updates the badge when the stream says the inbox changed", async () => {
    jest.spyOn(Math, "random").mockReturnValue(0);
    let count = 1;
    let push: (chunk: string) => void = () => {};
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count })),
      http.get(
        STREAM,
        () =>
          new HttpResponse(
            new ReadableStream({
              start(controller) {
                push = (chunk) =>
                  controller.enqueue(new TextEncoder().encode(chunk));
              },
            })
          )
      )
    );
    renderBell();
    await screen.findByRole("button", { name: "Notifications, 1 unread" });

    count = 2;
    push("event: inbox\ndata: {}\n\n");

    expect(
      await screen.findByRole("button", { name: "Notifications, 2 unread" })
    ).toBeInTheDocument();
    jest.restoreAllMocks();
  });

  it("closes the stream while the tab is hidden", async () => {
    const aborted = jest.fn();
    const opened = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(STREAM, ({ request }) => {
        opened();
        request.signal.addEventListener("abort", aborted);
        return new HttpResponse(new ReadableStream());
      })
    );
    renderBell();
    await waitFor(() => expect(opened).toHaveBeenCalledTimes(1));

    const visibility = jest.spyOn(document, "visibilityState", "get");
    visibility.mockReturnValue("hidden");
    document.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(aborted).toHaveBeenCalled());

    visibility.mockReturnValue("visible");
    document.dispatchEvent(new Event("visibilitychange"));
    await waitFor(() => expect(opened).toHaveBeenCalledTimes(2));
    visibility.mockRestore();
  });

  it("sends the unread and type filters to Synapse", async () => {
    const queries: string[] = [];
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, ({ request }) => {
        queries.push(new URL(request.url).search);
        return HttpResponse.json({ notifications: [], unread_count: 1 });
      })
    );
    await openBell(1);
    await userEvent.click(screen.getByRole("button", { name: /^Unread/ }));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Filter by type" }),
      "follow"
    );

    expect(await screen.findByText("No unread follows")).toBeInTheDocument();
    // The click's pointerdown loads the default list, and opening refreshes it.
    expect(queries).toEqual([
      "?limit=20",
      "?limit=20",
      "?limit=20&unread=true",
      "?limit=20&unread=true&event_type=follow",
    ]);
  });

  it("clears all only after confirming, and dismisses one with its ✕", async () => {
    const calls: string[] = [];
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 1,
          notifications: [notification(1, "follow", { actor })],
        })
      ),
      http.delete(`${ROOT}/1`, () => {
        calls.push("dismiss 1");
        return new HttpResponse(null, { status: 204 });
      }),
      http.post(`${ROOT}/dismiss-all`, () => {
        calls.push("dismiss all");
        return HttpResponse.json({ dismissed: 1 });
      })
    );
    await openBell(1);
    await screen.findByText(/started following you/);

    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    await userEvent.click(screen.getByRole("button", { name: "Clear all" }));
    expect(calls).toEqual(["dismiss 1"]);
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(calls).toEqual(["dismiss 1", "dismiss all"]));
  });

  it("shows cover art, falling back to the type icon when it fails", async () => {
    const recording = (track: string, art?: string) => ({
      type: "recording",
      name: track,
      artist_name: "Band",
      ...(art && { album_art_url: art }),
    });
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [
            notification(1, "thanks", {
              actor,
              recording: recording("Covered", "https://art.test/1.jpg"),
            }),
            notification(2, "thanks", {
              actor,
              recording: recording("Broken", "https://art.test/2.jpg"),
            }),
            notification(3, "thanks", { actor, recording: recording("Bare") }),
          ],
        })
      )
    );
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", { name: "Notifications, 0 unread" })
    );
    await screen.findByText("Covered");
    // Covers are decorative (alt=""), so they have no role to query by.
    const covers = screen.getAllByTestId("notification-cover");
    expect(covers.map((img) => img.getAttribute("src"))).toEqual([
      "https://art.test/1.jpg",
      "https://art.test/2.jpg",
    ]);

    fireEvent.error(covers[1]);
    // The broken cover falls back to the type icon; the other stays.
    expect(
      screen
        .getAllByTestId("notification-cover")
        .map((img) => img.getAttribute("src"))
    ).toEqual(["https://art.test/1.jpg"]);
  });

  it("looks up the cover by MBID when the event has none", async () => {
    const mbid = "6a0ce8f4-2c3f-4a43-9c4e-0f0b4f1d2a10";
    const lookedUp: Array<string | null> = [];
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [
            notification(1, "thanks", {
              actor,
              recording: {
                type: "recording",
                name: "Angel",
                artist_name: "Band",
                mbid,
              },
            }),
          ],
        })
      ),
      http.get("https://lb.test/1/metadata/recording/", ({ request }) => {
        lookedUp.push(new URL(request.url).searchParams.get("recording_mbids"));
        return HttpResponse.json({
          [mbid]: { release: { caa_id: 42, caa_release_mbid: "rel-1" } },
        });
      })
    );
    renderWithProviders(withQueryClient(<NotificationBell />), {
      APIService: new APIService("https://lb.test/1"),
      synapseUrl: SYNAPSE,
      musicbrainzAuth: { access_token: "token", refreshMBToken: jest.fn() },
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Notifications, 0 unread" })
    );

    expect(await screen.findByTestId("notification-cover")).toHaveAttribute(
      "src",
      "https://archive.org/download/mbid-rel-1/mbid-rel-1-42_thumb250.jpg"
    );
    expect(lookedUp).toEqual([mbid]);
  });

  it("says what a review is about and links to it", async () => {
    const mbid = "6a0ce8f4-2c3f-4a43-9c4e-0f0b4f1d2a10";
    const lookedUp: Array<string | null> = [];
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [
            notification(1, "cb_review", {
              actor,
              review: { id: "r1", rating: 4 },
              entity: {
                type: "release_group",
                mbid: "rg",
                name: "Mezzanine",
                artist_name: "Massive Attack",
                album_art_url: "https://art.test/rg.jpg",
              },
            }),
            notification(2, "cb_review", {
              actor,
              review: { id: "r2" },
              entity: {
                type: "recording",
                mbid,
                name: "Teardrop",
                artist_name: "Massive Attack",
              },
            }),
            notification(3, "cb_review", {
              actor,
              review: { id: "r3" },
              entity: { type: "artist", mbid: "a", name: "Massive Attack" },
            }),
            notification(4, "cb_review", {
              actor,
              review: { id: "r4" },
              entity: { type: "release", mbid: "rel", name: "Mezzanine" },
            }),
          ],
        })
      ),
      http.get("https://lb.test/1/metadata/recording/", ({ request }) => {
        lookedUp.push(new URL(request.url).searchParams.get("recording_mbids"));
        return HttpResponse.json({
          [mbid]: { release: { caa_id: 42, caa_release_mbid: "rel-1" } },
        });
      })
    );
    renderWithProviders(withQueryClient(<NotificationBell />), {
      APIService: new APIService("https://lb.test/1"),
      synapseUrl: SYNAPSE,
      musicbrainzAuth: { access_token: "token", refreshMBToken: jest.fn() },
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Notifications, 0 unread" })
    );

    const links = await screen.findAllByRole("link", {
      name: /a_friend reviewed/,
    });
    expect(links.map((link) => link.textContent)).toEqual([
      expect.stringContaining(
        "a_friend reviewed the album Mezzanine by Massive Attack"
      ),
      expect.stringContaining(
        "a_friend reviewed the track Teardrop by Massive Attack"
      ),
      expect.stringContaining("a_friend reviewed the artist Massive Attack"),
      expect.stringContaining("a_friend reviewed the release Mezzanine"),
    ]);
    expect(links.map((link) => link.getAttribute("href"))).toEqual([
      "https://critiquebrainz.org/review/r1",
      "https://critiquebrainz.org/review/r2",
      "https://critiquebrainz.org/review/r3",
      "https://critiquebrainz.org/review/r4",
    ]);
    // The album brings its cover, the track's is looked up, the others have none.
    await waitFor(() =>
      expect(
        screen
          .getAllByTestId("notification-cover")
          .map((img) => img.getAttribute("src"))
      ).toEqual([
        "https://art.test/rg.jpg",
        "https://archive.org/download/mbid-rel-1/mbid-rel-1-42_thumb250.jpg",
      ])
    );
    expect(lookedUp).toEqual([mbid]);
  });

  it("groups notifications into Today and Previously", async () => {
    const old = {
      ...notification(2, "follow", { actor }),
      created_at: "2026-01-01T00:00:00Z",
    };
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [notification(1, "follow", { actor }), old],
        })
      )
    );
    renderBell();
    await userEvent.click(
      await screen.findByRole("button", { name: "Notifications, 0 unread" })
    );

    expect(await screen.findByText("Today")).toBeInTheDocument();
    expect(screen.getByText("Previously")).toBeInTheDocument();
  });

  it.each([
    [false, "", "No notifications yet"],
    [true, "", "You're all caught up"],
    [false, "follow", "No follows yet"],
    [true, "personal_recording_recommendation", "No unread tracks sent to you"],
  ])(
    "says what is empty (unread only: %s, type: '%s')",
    async (unread, type, message) => {
      server.use(
        http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
        http.get(ROOT, () =>
          HttpResponse.json({ notifications: [], unread_count: 0 })
        )
      );
      renderBell();
      await userEvent.click(
        await screen.findByRole("button", { name: "Notifications, 0 unread" })
      );
      if (unread) {
        await userEvent.click(screen.getByRole("button", { name: /^Unread/ }));
      }
      if (type) {
        await userEvent.selectOptions(
          screen.getByRole("combobox", { name: "Filter by type" }),
          type
        );
      }
      expect(await screen.findByText(message)).toBeInTheDocument();
    }
  );

  it("warns that Clear all also clears what a filter hides", async () => {
    const cleared = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({ notifications: [], unread_count: 1 })
      ),
      http.post(`${ROOT}/dismiss-all`, () => {
        cleared();
        return HttpResponse.json({ dismissed: 3 });
      })
    );
    await openBell(1);
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Filter by type" }),
      "follow"
    );
    await screen.findByText("No follows yet");

    // The filtered list is empty, but other notifications may not be.
    await userEvent.click(screen.getByRole("button", { name: "Clear all" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Clear all notifications, not only follows? This can't be undone."
    );
    await userEvent.click(screen.getByRole("button", { name: "Clear" }));
    await waitFor(() => expect(cleared).toHaveBeenCalledTimes(1));
  });

  it("forgets an unconfirmed Clear all when the menu closes", async () => {
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 1,
          notifications: [notification(1, "follow", { actor })],
        })
      )
    );
    await openBell(1);
    await screen.findByText(/started following you/);
    await userEvent.click(screen.getByRole("button", { name: "Clear all" }));
    const bell = screen.getByRole("button", {
      name: "Notifications, 1 unread",
    });
    await userEvent.click(bell);
    await userEvent.click(bell);

    expect(
      await screen.findByRole("button", { name: "Clear all" })
    ).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("disables an action while Synapse is still doing it", async () => {
    let finish: () => void = () => {};
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 1,
          notifications: [notification(1, "follow", { actor })],
        })
      ),
      http.post(
        `${ROOT}/read-all`,
        () =>
          new Promise<Response>((resolve) => {
            finish = () => resolve(new HttpResponse(null, { status: 204 }));
          })
      ),
      http.delete(
        `${ROOT}/1`,
        () =>
          new Promise<Response>((resolve) => {
            finish = () => resolve(new HttpResponse(null, { status: 204 }));
          })
      )
    );
    await openBell(1);
    await screen.findByText(/started following you/);

    const markAll = screen.getByRole("button", { name: "Mark all read" });
    await userEvent.click(markAll);
    await waitFor(() => expect(markAll).toBeDisabled());
    finish();

    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    await userEvent.click(dismiss);
    await waitFor(() => expect(dismiss).toBeDisabled());
    finish();
  });

  it("opens links within ListenBrainz in the app and closes the menu", async () => {
    const read = jest.fn();
    const local = {
      username: "a_friend",
      url: `${window.location.origin}/user/a_friend/`,
    };
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 1 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 1,
          notifications: [notification(1, "follow", { actor: local })],
        })
      ),
      http.post(`${ROOT}/1/read`, () => {
        read();
        return new HttpResponse(null, { status: 204 });
      })
    );
    renderWithProviders(
      withQueryClient(
        <MemoryRouter initialEntries={["/"]}>
          <NotificationBell />
          <Routes>
            <Route path="/" element={<p>Home page</p>} />
            <Route path="/user/:name/" element={<p>Profile page</p>} />
          </Routes>
        </MemoryRouter>
      ),
      {
        synapseUrl: SYNAPSE,
        musicbrainzAuth: { access_token: "token", refreshMBToken: jest.fn() },
      },
      undefined,
      false
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Notifications, 1 unread" })
    );
    await userEvent.click(await screen.findByText(/started following you/));

    expect(await screen.findByText("Profile page")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /^Notifications/ })
    ).toHaveAttribute("aria-expanded", "false");
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
  });

  it("doesn't mark an already read notification read again", async () => {
    const read = jest.fn();
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [
            {
              ...notification(1, "notification", { actor, message: "Hi" }),
              read_at: new Date().toISOString(),
            },
          ],
        })
      ),
      http.post(`${ROOT}/1/read`, () => {
        read();
        return new HttpResponse(null, { status: 204 });
      })
    );
    await openBell(0);
    await userEvent.click(await screen.findByText("Hi"));
    await new Promise((resolve) => {
      setTimeout(resolve, 50);
    });
    expect(read).not.toHaveBeenCalled();
  });

  it("caps the badge at 99+", async () => {
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 250 }))
    );
    renderBell();
    const bell = await screen.findByRole("button", {
      name: "Notifications, 250 unread",
    });
    expect(bell).toHaveTextContent("99+");
  });

  it("looks each recording's cover up only once", async () => {
    const a = "6a0ce8f4-2c3f-4a43-9c4e-0f0b4f1d2a10";
    const b = "7b1df905-3d4a-4b54-8d5f-1f1c5a2e3b21";
    const thanks = (id: number, mbid: string) =>
      notification(id, "thanks", {
        actor,
        recording: {
          type: "recording",
          name: `Track ${id}`,
          artist_name: "Band",
          mbid,
        },
      });
    let notifications = [thanks(1, a)];
    const lookedUp: Array<string | null> = [];
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({ notifications, unread_count: 0 })
      ),
      http.get("https://lb.test/1/metadata/recording/", ({ request }) => {
        const mbids = new URL(request.url).searchParams.get("recording_mbids");
        lookedUp.push(mbids);
        return HttpResponse.json(
          Object.fromEntries(
            (mbids ?? "")
              .split(",")
              .map((m) => [m, { release: { caa_id: 1, caa_release_mbid: m } }])
          )
        );
      })
    );
    renderWithProviders(withQueryClient(<NotificationBell />), {
      APIService: new APIService("https://lb.test/1"),
      synapseUrl: SYNAPSE,
      musicbrainzAuth: { access_token: "token", refreshMBToken: jest.fn() },
    });
    const bell = await screen.findByRole("button", {
      name: "Notifications, 0 unread",
    });
    await userEvent.click(bell);
    await screen.findByTestId("notification-cover");

    notifications = [thanks(2, b), thanks(1, a)];
    await userEvent.click(bell);
    await userEvent.click(bell);
    await waitFor(() =>
      expect(screen.getAllByTestId("notification-cover")).toHaveLength(2)
    );
    expect(lookedUp).toEqual([a, b]);
  });

  it("follows only web links from event data", async () => {
    server.use(
      http.get(`${ROOT}/unread-count`, () => HttpResponse.json({ count: 0 })),
      http.get(ROOT, () =>
        HttpResponse.json({
          unread_count: 0,
          notifications: [
            notification(1, "follow", {
              // The unsafe link this test makes sure is never followed.
              // eslint-disable-next-line no-script-url
              actor: { username: "script", url: "javascript:alert(1)" },
            }),
            notification(2, "follow", {
              actor: { username: "broken", url: "http://[not a url" },
            }),
            notification(3, "follow", { actor }),
          ],
        })
      )
    );
    await openBell(0);

    await screen.findByText("script");
    expect(screen.queryByRole("link", { name: /script/ })).toBeNull();
    expect(screen.queryByRole("link", { name: /broken/ })).toBeNull();
    expect(screen.getByRole("link", { name: /a_friend/ })).toHaveAttribute(
      "href",
      actor.url
    );
  });
});
