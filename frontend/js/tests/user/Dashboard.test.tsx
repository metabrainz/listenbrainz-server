import * as React from "react";

import {
  screen,
  within,
  act,
  waitFor,
  waitForElementToBeRemoved,
  fireEvent,
} from "@testing-library/react";
import WS from "jest-websocket-mock";
import { SocketIO as mockSocketIO } from "mock-socket";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { SetupServerApi, setupServer } from "msw/node";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import NiceModal from "@ebay/nice-modal-react";

import * as recentListensProps from "../__mocks__/recentListensProps.json";
import Listens, { ListensProps } from "../../src/user/Dashboard";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

jest.mock("socket.io-client", () => ({
  ...mockSocketIO,
  io: mockSocketIO.connect,
}));

jest.unmock("react-toastify");

const userClickEvent = userEvent.setup();

const {
  latestListenTs,
  listens,
  oldestListenTs,
  user,
  userPinnedRecording,
} = recentListensProps;

const props: ListensProps = {
  latestListenTs,
  listens,
  oldestListenTs,
  user,
  userPinnedRecording,
  already_reported_user: false,
};

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
    },
  },
});

const queryKey = ["dashboard", {}, {}];

const reactQueryWrapper = ({ children }: any) => (
  <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
);

const currentUser = { id: 1, name: "iliekcomputers", auth_token: "fnord" };

let mockSearchParam = {};
jest.mock("react-router", () => ({
  ...jest.requireActual("react-router"),
  useSearchParams: () => {
    const [params, setParams] = jest
      .requireActual("react-router")
      .useSearchParams(mockSearchParam);
    return [
      params,
      (newParams: typeof mockSearchParam) => {
        mockSearchParam = newParams;
        setParams(newParams);
      },
    ];
  },
}));

jest.mock("react-datetime-picker/dist/entry.nostyle", () => {
  function MockDateTimePicker({
    onChange,
  }: {
    onChange: (date: Date) => void;
  }) {
    return (
      <input
        data-testid="mock-date-picker"
        onChange={(e) => onChange(new Date(e.target.value))}
      />
    );
  }
  return MockDateTimePicker;
});

describe("Dashboard page", () => {
  jest.setTimeout(10000);
  let server: SetupServerApi;
  beforeAll(async () => {
    const handlers = [
      http.post("/", async (path) => HttpResponse.json(props)),
      http.get("/1/user/*/following", async (path) =>
        HttpResponse.json({ following: [] })
      ),
      http.get("/1/user/*/followers", async (path) =>
        HttpResponse.json({ followers: [] })
      ),
      http.get("/1/user/*/similar-users", async (path) => {
        HttpResponse.json({ payload: [] });
      }),
      http.get("/1/user/*/listen-count", async (path) =>
        HttpResponse.json({ payload: { count: 42 } })
      ),
      http.post("/1/delete-listen", async (path) => HttpResponse.json({})),
      http.get("/1/user/*/similar-to/*", async (path) =>
        HttpResponse.json({ payload: [] })
      ),
      http.get("/1/stats/user/*/artists", async (path) =>
        HttpResponse.json({ payload: [] })
      ),
    ];
    server = setupServer(...handlers);
    server.listen();
  });
  afterEach(async () => {
    await queryClient.cancelQueries();
    queryClient.clear();
    server.resetHandlers();
    mockSearchParam = {};
    window.history.replaceState({}, "", "/");
  });
  afterAll(() => {
    server.close();
  });

  it("renders correctly on the profile page", async () => {
    renderWithProviders(
      <Listens />,
      {
        currentUser,
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    expect(screen.getAllByTestId("listen")).toHaveLength(26);
  });

  it("shows the user's listen count component", async () => {
    renderWithProviders(
      <Listens />,
      {
        currentUser,
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    // Ensure we show a listen count card component, but don't test the contents
    // Tests for it are in ListenCountCard.test.tsx
    screen.getByTestId("listen-count-card");
  });

  it("calls API and removeListenFromListenList correctly, and updates the state", async () => {
    renderWithProviders(
      <Listens />,
      {
        currentUser,
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    expect(await screen.findAllByTestId("listen")).toHaveLength(26);

    const listensContainer = await screen.findByTestId("listens");
    const listenCards = await within(listensContainer).findAllByTestId(
      "listen"
    );
    const listenToDelete = listenCards[0];

    const deleteButton = within(listenToDelete).getByRole("menuitem", {
      name: "Delete Listen",
    });

    await userEvent.click(deleteButton);

    await waitForElementToBeRemoved(
      within(listenToDelete!).queryByRole("menuitem", {
        name: "Delete Listen",
      })
    );

    expect(await screen.findAllByTestId("listen")).toHaveLength(25);
  });

  it("does not render delete button if user is not logged in", async () => {
    renderWithProviders(
      <Listens />,
      {
        currentUser: {
          name: "foobar",
        },
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    const deleteButton = screen.queryAllByRole("menuitem", {
      name: "Delete Listen",
    });
    expect(deleteButton).toHaveLength(0);
  });

  it("does nothing if the user has no auth token", async () => {
    renderWithProviders(
      <Listens />,
      {
        currentUser: {
          name: "iliekcomputers",
          auth_token: undefined,
        },
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    const listensContainer = await screen.findByTestId("listens");
    const listenCards = await within(listensContainer).findAllByTestId(
      "listen"
    );
    expect(listenCards).toHaveLength(25);
    const listenToDelete = listenCards[0];

    const deleteButton = within(listenToDelete).getByRole("menuitem", {
      name: "Delete Listen",
    });
    await userEvent.click(deleteButton);

    expect(listenCards).toHaveLength(25);
  });

  it("doesn't call removeListenFromListenList or update state if status code is not 200", async () => {
    server.use(
      http.post("/1/delete-listen", async (path) => {
        return HttpResponse.json({}, { status: 418 });
      })
    );
    renderWithProviders(
      <Listens />,
      {
        currentUser,
      },
      {
        wrapper: reactQueryWrapper,
      }
    );

    await waitFor(() => {
      // Wait for data to be successfully loaded
      const state = queryClient.getQueryState(queryKey);
      expect(state?.status === "success").toBeTruthy();
    });

    const listensContainer = await screen.findByTestId("listens");
    const listenCards = await within(listensContainer).findAllByTestId(
      "listen"
    );
    expect(listenCards).toHaveLength(25);
    const listenToDelete = listenCards[0];

    const deleteButton = within(listenToDelete).getByRole("menuitem", {
      name: "Delete Listen",
    });
    await userEvent.click(deleteButton);

    expect(listenCards).toHaveLength(25);
  });

  describe("deleting all listens of a song", () => {
    const song = "2f3d422f-8890-41a1-9762-fbe16f107c31";
    const makeListen = (
      listenedAt: number,
      msid: string,
      submittedMBID?: string,
      mappedMBID?: string
    ) => ({
      listened_at: listenedAt,
      user_name: currentUser.name,
      track_metadata: {
        artist_name: "Portishead",
        track_name: `Strangers ${listenedAt}`,
        additional_info: {
          recording_msid: msid,
          recording_mbid: submittedMBID,
        },
        mbid_mapping: mappedMBID
          ? { recording_mbid: mappedMBID, release_mbid: "", artist_mbids: [] }
          : undefined,
      },
    });
    let requestBodies: any[];

    const renderPage = async (
      pageListens: any[],
      count: number,
      serverListens = pageListens
    ) => {
      requestBodies = [];
      server.use(
        http.get("/1/user/*/listens", ({ request }) => {
          const minTs = Number(new URL(request.url).searchParams.get("min_ts"));
          return HttpResponse.json({
            payload: {
              listens: serverListens.filter((l) => l.listened_at > minTs),
            },
          });
        }),
        http.post("/", () =>
          HttpResponse.json({
            ...props,
            listens: pageListens,
            userPinnedRecording: undefined,
          })
        ),
        http.post("/1/delete-recording-listens", async ({ request }) => {
          requestBodies.push(await request.json());
          return HttpResponse.json({ status: "ok", count });
        })
      );
      renderWithProviders(
        <NiceModal.Provider>
          <Listens />
        </NiceModal.Provider>,
        { currentUser },
        { wrapper: reactQueryWrapper }
      );
      await screen.findAllByTestId("listen");
    };

    const openConfirmation = async () => {
      await userEvent.click(
        within(screen.getAllByTestId("listen")[0]).getByRole("menuitem", {
          name: "Delete all song listens",
        })
      );
      return screen.findByRole("dialog");
    };

    it("removes the listens linked to the same recording after confirmation", async () => {
      await renderPage(
        [
          makeListen(1586523524, "msid-1", song),
          makeListen(1586523523, "msid-2", undefined, song),
          // linked to another recording, the submitted MBID is preferred over the mapping
          makeListen(1586523522, "msid-1", "other-song", song),
          makeListen(1586523521, "msid-1"),
        ],
        12
      );
      const dialog = await openConfirmation();
      expect(dialog).toHaveTextContent("Strangers 1586523524");
      expect(dialog).toHaveTextContent("Portishead");
      expect(requestBodies).toEqual([]);

      await userEvent.click(within(dialog).getByText("Delete all listens"));

      expect(
        await screen.findByText(/12 listens are scheduled for deletion/)
      ).toBeInTheDocument();
      expect(requestBodies).toEqual([{ recording_mbid: song }]);
      expect(screen.getAllByTestId("listen")).toHaveLength(2);
      expect(screen.getByText("Strangers 1586523522")).toBeInTheDocument();
      expect(screen.getByText("Strangers 1586523521")).toBeInTheDocument();
      // the page boundaries still are those of the first and last listen that were loaded
      expect(
        screen.getByLabelText("Navigate to more recent listens")
      ).toHaveAttribute("href", "/?min_ts=1586523524");
    });

    it("uses the MSID for listens that are not linked", async () => {
      await renderPage(
        [
          makeListen(1586523524, "msid-1"),
          makeListen(1586523523, "msid-1"),
          makeListen(1586523522, "msid-2"),
        ],
        0
      );
      const dialog = await openConfirmation();
      await userEvent.click(within(dialog).getByText("Delete all listens"));

      expect(
        await screen.findByText(/no more listens of this song/)
      ).toBeInTheDocument();
      expect(requestBodies).toEqual([{ recording_msid: "msid-1" }]);
      expect(screen.getAllByTestId("listen")).toHaveLength(1);
    });

    it("asks the server for the current link of the listen", async () => {
      const otherSong = "2cfad207-3f55-4aec-8120-86cf66e34d59";
      const outdatedListen = makeListen(1586523524, "msid-1", undefined, song);
      const currentListen = {
        ...outdatedListen,
        track_metadata: {
          ...outdatedListen.track_metadata,
          mbid_mapping: {
            recording_mbid: otherSong,
            recording_name: "Immigrant Song",
            artists: [
              {
                artist_credit_name: "Led Zeppelin",
                artist_mbid: "",
                join_phrase: "",
              },
            ],
          },
        },
      };
      const sameSong = makeListen(1586523523, "msid-2", undefined, song);
      await renderPage([outdatedListen, sameSong], 2, [
        // another listen that was submitted for the same second
        makeListen(1586523524, "msid-3", undefined, song),
        currentListen,
        sameSong,
      ]);

      const dialog = await openConfirmation();
      expect(dialog).toHaveTextContent("Immigrant Song by Led Zeppelin");
      await userEvent.click(within(dialog).getByText("Delete all listens"));

      await waitFor(() =>
        expect(screen.getAllByTestId("listen")).toHaveLength(1)
      );
      expect(requestBodies).toEqual([{ recording_mbid: otherSong }]);
      expect(screen.getByText("Strangers 1586523523")).toBeInTheDocument();
    });

    it("only deletes one song when two are clicked in a row", async () => {
      await renderPage(
        [makeListen(1586523524, "msid-1"), makeListen(1586523523, "msid-2")],
        1
      );
      const menuItems = screen.getAllByRole("menuitem", {
        name: "Delete all song listens",
      });
      fireEvent.click(menuItems[0]);
      fireEvent.click(menuItems[1]);

      const dialog = await screen.findByRole("dialog");
      expect(dialog).toHaveTextContent("Strangers 1586523524");
      await userEvent.click(within(dialog).getByText("Delete all listens"));
      await waitFor(() =>
        expect(screen.getAllByTestId("listen")).toHaveLength(1)
      );
      expect(requestBodies).toEqual([{ recording_msid: "msid-1" }]);
    });

    it("does not ask for confirmation if the listen is already deleted", async () => {
      await renderPage([makeListen(1586523524, "msid-1")], 1, []);
      await userEvent.click(
        screen.getByRole("menuitem", { name: "Delete all song listens" })
      );

      expect(
        await screen.findByText(/This listen was not found/)
      ).toBeInTheDocument();
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      expect(requestBodies).toEqual([]);
    });

    it("keeps the listens on the page if the request fails", async () => {
      await renderPage([makeListen(1586523524, "msid-1")], 1);
      server.use(
        http.post("/1/delete-recording-listens", () =>
          HttpResponse.json({ error: "Nope" }, { status: 400 })
        )
      );
      const dialog = await openConfirmation();
      await userEvent.click(within(dialog).getByText("Delete all listens"));

      expect(
        await screen.findByText("Error while deleting listens")
      ).toBeInTheDocument();
      expect(screen.getAllByTestId("listen")).toHaveLength(1);
    });

    it("does not delete anything when cancelled", async () => {
      await renderPage([makeListen(1586523524, "msid-1")], 1);
      const dialog = await openConfirmation();
      await userEvent.click(within(dialog).getByText("Cancel"));

      await waitFor(() => expect(dialog).not.toBeInTheDocument());
      expect(requestBodies).toEqual([]);
      expect(screen.getAllByTestId("listen")).toHaveLength(1);
    });
  });

  describe("websocket features", () => {
    const mockListen: Listen = {
      track_metadata: {
        artist_name: "FNORD",
        track_name: "Have you seen the FNORDs?",
        additional_info: {
          recording_msid: "a6a0d9da-475b-45cb-a5a8-087caa1a121a",
        },
      },
      listened_at: Date.now(),
      listened_at_iso: "2020-04-10T10:12:04Z",
      user_name: "mr_monkey",
      playing_now: true,
    };
    let websocketServer: WS;

    beforeEach(() => {
      websocketServer = new WS("http://localhost");
      // Leaving these commented out for easier debugging
      // websocketServer.on("connection", (server) => {
      //   console.log("onconnection", server);
      // });
      // websocketServer.on("message", (x) => {
      //   console.log("onmessage", x);
      // });
      // websocketServer.on("close", (server) => {
      //   console.log("onclose", server);
      // });
      // websocketServer.on("json", (server) => {
      //   console.log("received 'json' type message", server);
      // });
    });

    afterEach(() => {
      WS.clean();
    });

    it("sets up a websocket connection with correct parameters", async () => {
      let receivedUserNameMessage = false;
      // Connection message from the client to the server
      // Cannot currently test this with "expect(…).toReceiveMessage" with mock-socket
      // because contrarily to socket.io it does not allow arbitrary types of messages
      // in our case socket.emit("json",{user:username}) message type
      const returnPromise = new Promise<void>((resolve, reject) => {
        // @ts-ignore
        websocketServer.on("json", (userJson) => {
          try {
            expect(userJson).toEqual({ user: "iliekcomputers" });
            receivedUserNameMessage = true;
            resolve();
          } catch (error) {
            reject(error);
          }
        });
      });

      renderWithProviders(
        <Listens />,
        {
          currentUser,
        },
        {
          wrapper: reactQueryWrapper,
        }
      );

      await waitFor(() => {
        // Wait for data to be successfully loaded
        const state = queryClient.getQueryState(queryKey);
        expect(state?.status === "success").toBeTruthy();
      });

      await websocketServer.connected;
      await returnPromise; // See at the beginning of this test

      const websocketClients = websocketServer.server.clients();
      expect(websocketClients.length).toBeGreaterThanOrEqual(1);
      expect(receivedUserNameMessage).toBeTruthy();
    });

    it('calls correct handler for "listen" event', async () => {
      renderWithProviders(
        <Listens />,
        {
          currentUser,
        },
        {
          wrapper: reactQueryWrapper,
        }
      );

      await waitFor(() => {
        // Wait for data to be successfully loaded
        const state = queryClient.getQueryState(queryKey);
        expect(state?.status === "success").toBeTruthy();
      });

      await websocketServer.connected;

      expect(screen.queryByTestId("webSocketListens")).not.toBeInTheDocument();
      expect(screen.queryAllByTestId("listen")).toHaveLength(26);
      // send the message to the client

      await act(async () => {
        websocketServer.server.emit("listen", JSON.stringify(mockListen));
      });
      const websocketListensContainer = await screen.findByTestId(
        "webSocketListens",
        {}
      );
      const wsListens = within(websocketListensContainer).queryAllByTestId(
        "listen"
      );
      expect(wsListens).toHaveLength(1);
      expect(screen.queryAllByTestId("listen")).toHaveLength(27);
    });

    it('calls correct event for "playing_now" event', async () => {
      renderWithProviders(
        <Listens />,
        {
          currentUser,
        },
        {
          wrapper: reactQueryWrapper,
        }
      );

      await waitFor(() => {
        // Wait for data to be successfully loaded
        const state = queryClient.getQueryState(queryKey);
        expect(state?.status === "success").toBeTruthy();
      });

      await websocketServer.connected;
      expect(screen.queryAllByTestId("listen")).toHaveLength(26);

      const playingNowListen: Listen = {
        ...mockListen,
        listened_at: Date.now(),
        playing_now: true,
      };

      await waitFor(() => {
        websocketServer.server.emit(
          "playing_now",
          JSON.stringify(playingNowListen)
        );
      });
      const listenCards = screen.queryAllByTestId("listen");
      expect(listenCards).toHaveLength(27);
      await screen.findByTitle(playingNowListen.track_metadata.track_name, {});
    });

    it("crops the websocket listens array to a maximum of 7", async () => {
      renderWithProviders(
        <Listens />,
        {
          currentUser,
        },
        {
          wrapper: reactQueryWrapper,
        }
      );

      await waitFor(() => {
        // Wait for data to be successfully loaded
        const state = queryClient.getQueryState(queryKey);
        expect(state?.status === "success").toBeTruthy();
      });

      await websocketServer.connected;

      // Add 7 new listens
      await waitFor(async () => {
        for (let index = 0; index < 8; index += 1) {
          // Prevent the "Encountered two children with the same key" warning message
          // by having a different timestamp for each listen
          websocketServer.server.emit(
            "listen",
            JSON.stringify({ ...mockListen, listened_at: Date.now() + index })
          );
        }
      });

      const websocketListensContainer = await screen.findByTestId(
        "webSocketListens"
      );
      const wsListens = within(websocketListensContainer).queryAllByTestId(
        "listen"
      );
      expect(wsListens).toHaveLength(7);

      // Add a few more, the process should crop to 7 max
      await act(async () => {
        websocketServer.server.emit(
          "listen",
          JSON.stringify({ ...mockListen, listened_at: Date.now() })
        );
      });
      await act(async () => {
        websocketServer.server.emit(
          "listen",
          JSON.stringify({ ...mockListen, listened_at: Date.now() })
        );
      });
      await act(async () => {
        websocketServer.server.emit(
          "listen",
          JSON.stringify({ ...mockListen, listened_at: Date.now() })
        );
      });

      // Should still have 7 listens
      expect(wsListens).toHaveLength(7);
    });
  });

  describe("Pagination", () => {
    afterEach(() => {
      jest.clearAllMocks();
    });

    const deleteListenCard = async (listenCard: HTMLElement) => {
      await userEvent.click(
        within(listenCard).getByRole("menuitem", { name: "Delete Listen" })
      );
      await waitForElementToBeRemoved(listenCard, { timeout: 2500 });
    };

    it.each(["newest", "oldest"])(
      "keeps page navigation after deleting every visible listen (%s first)",
      async (firstDeleted) => {
        server.use(
          http.post("/", () =>
            HttpResponse.json({
              ...props,
              listens: [listens[0], listens[listens.length - 1]],
              latestListenTs: 1586524000,
              userPinnedRecording: undefined,
            })
          )
        );

        renderWithProviders(
          <Listens />,
          { currentUser },
          { wrapper: reactQueryWrapper }
        );

        const listensContainer = await screen.findByTestId("listens");
        const listenCards = within(listensContainer).getAllByTestId("listen");
        if (firstDeleted === "oldest") {
          listenCards.reverse();
        }
        await deleteListenCard(listenCards[0]);
        expect(
          screen.getByLabelText("Navigate to more recent listens")
        ).toHaveAttribute("href", "/?min_ts=1586523524");
        expect(
          screen.getByLabelText("Navigate to older listens")
        ).toHaveAttribute("href", "/?max_ts=1586440536");
        await deleteListenCard(listenCards[1]);

        const newerButton = screen.getByLabelText(
          "Navigate to more recent listens"
        );
        expect(newerButton).toHaveAttribute("aria-disabled", "false");
        expect(newerButton).toHaveAttribute("href", "/?min_ts=1586523524");
        const olderButton = screen.getByLabelText("Navigate to older listens");
        expect(olderButton).toHaveAttribute("aria-disabled", "false");
        expect(olderButton).toHaveAttribute("href", "/?max_ts=1586440536");
        expect(screen.getByText("No more listens to show")).toBeInTheDocument();
        expect(screen.queryByText("Get listening")).not.toBeInTheDocument();
      }
    );

    it("loads the older page after deleting every visible listen", async () => {
      server.use(
        http.post("/", () =>
          HttpResponse.json({
            ...props,
            listens: [listens[0]],
            userPinnedRecording: undefined,
          })
        )
      );

      renderWithProviders(
        <MemoryRouter>
          <Listens />
        </MemoryRouter>,
        { currentUser },
        { wrapper: reactQueryWrapper },
        false
      );

      const listenCard = await screen.findByTestId("listen");
      await deleteListenCard(listenCard);

      server.use(
        http.post("/", () =>
          HttpResponse.json({
            ...props,
            listens: [
              {
                ...listens[0],
                listened_at: 1586400000,
                track_metadata: {
                  ...listens[0].track_metadata,
                  track_name: "Older page track",
                },
              },
            ],
            oldestListenTs: 1586300000,
            userPinnedRecording: undefined,
          })
        )
      );

      await userEvent.click(screen.getByLabelText("Navigate to older listens"));

      expect(await screen.findByTitle("Older page track")).toBeInTheDocument();
      expect(
        queryClient.getQueryState(["dashboard", {}, { max_ts: "1586523524" }])
          ?.status
      ).toBe("success");
      expect(
        screen.getByLabelText("Navigate to more recent listens")
      ).toHaveAttribute("href", "/?min_ts=1586400000");
      expect(
        screen.getByLabelText("Navigate to older listens")
      ).toHaveAttribute("href", "/?max_ts=1586400000");
    });

    it.each([
      ["newest", 1586523524, 1586440000, "true", "false"],
      ["oldest", 1586524000, 1586523524, "false", "true"],
    ])(
      "preserves navigation limits after deleting the last listen on the %s page",
      async (
        _page,
        newestTimestamp,
        oldestTimestamp,
        newerDisabled,
        olderDisabled
      ) => {
        server.use(
          http.post("/", () =>
            HttpResponse.json({
              ...props,
              listens: [listens[0]],
              latestListenTs: newestTimestamp,
              oldestListenTs: oldestTimestamp,
              userPinnedRecording: undefined,
            })
          )
        );

        renderWithProviders(
          <Listens />,
          { currentUser },
          { wrapper: reactQueryWrapper }
        );

        const listenCard = await screen.findByTestId("listen");
        await deleteListenCard(listenCard);

        expect(
          screen.getByLabelText("Navigate to more recent listens")
        ).toHaveAttribute("aria-disabled", newerDisabled);
        expect(
          screen.getByLabelText("Navigate to most recent listens")
        ).toHaveAttribute("aria-disabled", newerDisabled);
        expect(
          screen.getByLabelText("Navigate to older listens")
        ).toHaveAttribute("aria-disabled", olderDisabled);
        expect(
          screen.getByLabelText("Navigate to oldest listens")
        ).toHaveAttribute("aria-disabled", olderDisabled);
      }
    );

    it("does not show pagination for an account with no listens", async () => {
      server.use(
        http.post("/", () =>
          HttpResponse.json({
            ...props,
            listens: [],
            latestListenTs: 0,
            oldestListenTs: 0,
            userPinnedRecording: undefined,
          })
        )
      );

      renderWithProviders(
        <Listens />,
        { currentUser },
        { wrapper: reactQueryWrapper }
      );

      await waitFor(() => {
        expect(queryClient.getQueryState(queryKey)?.status).toBe("success");
      });
      expect(screen.getByText("Get listening")).toBeInTheDocument();
      expect(
        screen.queryByLabelText("Navigate to older listens")
      ).not.toBeInTheDocument();
    });

    describe("handleClickOlder", () => {
      it("older button should be disabled if there is no older listens timestamp", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              oldestListenTs: listens[listens.length - 1].listened_at,
            });
          })
        );

        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        // button should be disabled if last listen's listened_at <= oldestListenTs
        const olderButton = await screen.findByLabelText(
          "Navigate to older listens"
        );
        expect(olderButton).toHaveAttribute("aria-disabled", "true");
        await userClickEvent.click(olderButton);
      });

      it("older button should have a link to older listen page", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              oldestListenTs: Math.round(
                new Date("2019-04-09T10:12:04Z").getTime() / 1000
              ),
            });
          })
        );
        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          },
          true
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        const olderButton = await screen.findByLabelText(
          "Navigate to older listens"
        );
        expect(olderButton).toHaveAttribute("aria-disabled", "false");
        expect(olderButton).toHaveAttribute("href", "/?max_ts=1586440536");
      });
    });

    describe("handleClickNewer", () => {
      it("newer button should be disabled if there is no newer listens timestamp", async () => {
        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        // button should be disabled if last previousListenTs >= earliest timestamp
        const newerButton = await screen.findByLabelText(
          "Navigate to more recent listens"
        );
        expect(newerButton).toHaveAttribute("aria-disabled", "true");
      });

      it("newer button should have a link to newer listen page", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              latestListenTs: new Date("2021-09-14T03:16:16.161Z").getTime(),
            });
          })
        );
        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        const newerButton = await screen.findByLabelText(
          "Navigate to more recent listens"
        );

        expect(newerButton).toHaveAttribute("aria-disabled", "false");
        expect(newerButton).toHaveAttribute("href", "/?min_ts=1586523524");
      });
    });

    describe("handleClickOldest", () => {
      it("does nothing if there is no older listens timestamp", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              oldestListenTs: listens[listens.length - 1].listened_at,
            });
          })
        );

        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        // button should be disabled if last listen's listened_at <= oldestListenTs
        const oldestButton = await screen.findByLabelText(
          "Navigate to oldest listens"
        );
        expect(oldestButton).toHaveAttribute("aria-disabled", "true");
      });

      it("oldest button should have a link to oldest listen page", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              oldestListenTs: Math.round(
                new Date("2019-04-09T10:12:04Z").getTime() / 1000
              ),
            });
          })
        );
        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        const oldestButton = await screen.findByLabelText(
          "Navigate to oldest listens"
        );
        expect(oldestButton).toHaveAttribute("aria-disabled", "false");
        expect(oldestButton).toHaveAttribute("href", "/?min_ts=1554804723");
      });
    });
    describe("handleClickNewest", () => {
      it("newest button is disabled if there is no more recent listens timestamp", async () => {
        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              latestListenTs: listens[0].listened_at,
            });
          })
        );

        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        // button should be disabled if last listen's listened_at <= oldestListenTs
        const newestButton = await screen.findByLabelText(
          "Navigate to most recent listens"
        );
        expect(newestButton).toHaveAttribute("aria-disabled", "true");
      });

      it("newest button should have a link to newest listen page", async () => {
        const timestamp = Math.round(
          new Date("2024-09-14T03:16:16.161Z").getTime() / 1000
        );

        server.use(
          http.post("/", async (path) => {
            return HttpResponse.json({
              ...props,
              latestListenTs: timestamp,
            });
          })
        );

        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          // Wait for data to be successfully loaded
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        const newestButton = await screen.findByLabelText(
          "Navigate to most recent listens"
        );

        expect(newestButton).toHaveAttribute("href", "/");
        expect(newestButton).toHaveAttribute("aria-disabled", "false");
      });
    });

    describe("DateTimePicker", () => {
      it("updates search params with max_ts when a date is selected", async () => {
        renderWithProviders(
          <Listens />,
          {
            currentUser,
          },
          {
            wrapper: reactQueryWrapper,
          }
        );

        await waitFor(() => {
          const state = queryClient.getQueryState(queryKey);
          expect(state?.status === "success").toBeTruthy();
        });

        const datePicker = screen.getByTestId("mock-date-picker");
        // Trigger change with a specific date
        fireEvent.change(datePicker, { target: { value: "2024-03-14" } });

        // The expected timestamp for 2024-03-15 00:00:00 in Europe/London (GMT) is 1710460800
        await waitFor(() => {
          expect(mockSearchParam).toEqual({ max_ts: "1710460800" });
        });
      });
    });
  });
});
