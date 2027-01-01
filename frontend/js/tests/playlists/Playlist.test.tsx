import * as React from "react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import NiceModal from "@ebay/nice-modal-react";
import APIService from "../../src/utils/APIService";
import PlaylistPage, {
  syncShuffledTracksWithPlaylist,
} from "../../src/playlists/Playlist";
import * as playlistPageProps from "../__mocks__/playlistPageProps.json";
import { MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION } from "../../src/playlists/utils";
import {
  renderWithProviders,
  textContentMatcher,
} from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper } from "../test-react-query";

jest.mock("../../src/utils/SearchTrackOrMBID");

jest.unmock("react-toastify");

type User = ReturnType<typeof userEvent.setup>;

const { playlist } = playlistPageProps;

const router = createMemoryRouter(
  [
    {
      path: "/playlist/:playlistID/",
      element: <PlaylistPage />,
      loader: () => ({
        playlist,
      }),
    },
  ],
  {
    initialEntries: ["/", "/playlist/123"],
    initialIndex: 1,
  }
);

describe("PlaylistPage", () => {
  it("renders correctly", () => {
    renderWithProviders(
      <RouterProvider router={router} />,
      {},
      {
        wrapper: ReactQueryWrapper,
      },
      false
    );
    screen.getByTestId("playlist");
    screen.getByText(textContentMatcher("1980s flashback jams"));
    screen.getByText(textContentMatcher("Your lame 80s music"));
  });

  it("hides exportPlaylistToSpotify button if playlist permissions are absent", async () => {
    const user = userEvent.setup();
    renderWithProviders(
      <RouterProvider router={router} />,
      {},
      { wrapper: ReactQueryWrapper },
      false
    );
    await user.click(screen.getByRole("button", { name: /options/i }));
    // Button exists but is disabled when permissions are missing
    const exportButton = screen.getByRole("button", {
      name: /export to spotify/i,
    });
    expect(exportButton).toHaveClass("disabled");
  });

  it("shows exportPlaylistToSpotify button if playlist permissions are present", async () => {
    const user = userEvent.setup();
    const alternativeContextMock = {
      spotifyAuth: {
        access_token: "heyo",
        refresh_token: "news",
        permission: [
          "playlist-modify-public",
          "playlist-modify-private",
          "streaming",
        ] as Array<SpotifyPermission>,
      },
    };
    renderWithProviders(
      <RouterProvider router={router} />,
      alternativeContextMock,
      { wrapper: ReactQueryWrapper },
      false
    );
    await user.click(screen.getByRole("button", { name: /options/i }));
    screen.getByText("Export to Spotify", { exact: false });
  });

  it("sorts playlist tracks in the UI", async () => {
    const makeTrack = (
      id: string,
      title: string,
      creator: string,
      addedAt: string
    ): JSPFTrack => ({
      id,
      identifier: `https://musicbrainz.org/recording/${id}`,
      title,
      creator,
      extension: {
        "https://musicbrainz.org/doc/jspf#track": {
          added_by: "tester",
          added_at: addedAt,
        },
      },
    });

    const playlistForSortTest: JSPFObject = {
      playlist: {
        creator: "tester",
        identifier:
          "https://listenbrainz.org/playlist/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        date: "2026-01-01T00:00:00Z",
        title: "Sort test playlist",
        track: [
          makeTrack(
            "11111111-1111-1111-1111-111111111111",
            "Zoo",
            "Bravo",
            "2026-01-01T00:00:00Z"
          ),
          makeTrack(
            "22222222-2222-2222-2222-222222222222",
            "Alpha",
            "Charlie",
            "2026-03-02T00:00:00Z"
          ),
          makeTrack(
            "33333333-3333-3333-3333-333333333333",
            "Mango",
            "Able",
            "2026-04-03T00:00:00Z"
          ),
        ],
        extension: {
          [MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION]: {
            public: true,
            collaborators: [],
          },
        },
      },
    };

    const sortRouter = createMemoryRouter(
      [
        {
          path: "/playlist/:playlistID/",
          element: <PlaylistPage />,
          loader: () => ({
            playlist: playlistForSortTest,
            coverArtGridOptions: [],
            coverArt: null,
          }),
        },
      ],
      {
        initialEntries: ["/playlist/sort-test/"],
      }
    );

    renderWithProviders(
      <RouterProvider router={sortRouter} />,
      {},
      { wrapper: ReactQueryWrapper },
      false
    );

    await screen.findByTestId("playlist");

    const knownTitles = ["Zoo", "Alpha", "Mango"];

    const getRenderedTitles = async () => {
      const listens = await screen.findAllByTestId("listen");

      return listens.map((listen) => {
        return (
          knownTitles.find((title) => within(listen).queryByText(title)) ?? null
        );
      });
    };

    const user = userEvent.setup();
    const sortSelect = screen.getByRole("combobox");

    const expectSortedOrder = async (
      option: string,
      expectedTitles: string[]
    ) => {
      await user.selectOptions(sortSelect, option);
      expect(await getRenderedTitles()).toEqual(expectedTitles);
    };

    // Default order
    expect(await getRenderedTitles()).toEqual(["Zoo", "Alpha", "Mango"]);

    await expectSortedOrder("Title (A-Z)", ["Alpha", "Mango", "Zoo"]);

    await expectSortedOrder("Artist (A-Z)", ["Mango", "Zoo", "Alpha"]);

    await expectSortedOrder("Recently Added", ["Mango", "Alpha", "Zoo"]);
  });

  describe("move to position", () => {
    const zoo = "11111111-1111-1111-1111-111111111111";
    const alpha = "22222222-2222-2222-2222-222222222222";
    const mango = "33333333-3333-3333-3333-333333333333";
    const playlistID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    const titles = ["Zoo", "Alpha", "Mango"];

    const makeTrack = (id: string, title: string): JSPFTrack => ({
      id,
      identifier: `https://musicbrainz.org/recording/${id}`,
      title,
      creator: "Someone",
    });

    const renderMovePlaylist = (
      tracks: JSPFTrack[],
      apiService: APIService,
      creator = "FNORD"
    ) => {
      const moveRouter = createMemoryRouter(
        [
          {
            path: "/playlist/:playlistID/",
            element: (
              <NiceModal.Provider>
                <PlaylistPage />
              </NiceModal.Provider>
            ),
            loader: () => ({
              playlist: {
                playlist: {
                  creator,
                  identifier: `https://listenbrainz.org/playlist/${playlistID}`,
                  date: "2026-01-01T00:00:00Z",
                  title: "Move test playlist",
                  track: tracks,
                  extension: {
                    [MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION]: {
                      public: true,
                      collaborators: [],
                    },
                  },
                },
              },
              coverArtGridOptions: [],
              coverArt: null,
            }),
          },
        ],
        { initialEntries: ["/playlist/move-test/"] }
      );
      renderWithProviders(
        <RouterProvider router={moveRouter} />,
        { APIService: apiService },
        { wrapper: ReactQueryWrapper },
        false
      );
    };

    const getRenderedTitles = async () => {
      const listens = await screen.findAllByTestId("listen");
      return listens.map(
        (listen) =>
          titles.find((title) => within(listen).queryByText(title)) ?? null
      );
    };

    const openMoveDialog = async (user: User, trackIndex: number) => {
      const listens = await screen.findAllByTestId("listen");
      await user.click(
        within(listens[trackIndex]).getByRole("button", {
          name: "More actions",
        })
      );
      await user.click(
        within(listens[trackIndex]).getByRole("menuitem", {
          name: "Move to position",
        })
      );
      const dialog = await screen.findByRole("dialog");
      return { dialog, input: within(dialog).getByRole("spinbutton") };
    };

    const enterPosition = async (user: User, position: string) => {
      const { dialog, input } = await openMoveDialog(user, 2);
      await user.clear(input);
      await user.type(input, position);
      return dialog;
    };

    it("moves a track to a chosen position", async () => {
      const apiService = new APIService("api.example.org");
      const moveSpy = jest
        .spyOn(apiService, "movePlaylistItem")
        .mockResolvedValue(200);
      renderMovePlaylist(
        [
          makeTrack(zoo, "Zoo"),
          makeTrack(alpha, "Alpha"),
          makeTrack(mango, "Mango"),
        ],
        apiService
      );
      expect(await getRenderedTitles()).toEqual(["Zoo", "Alpha", "Mango"]);

      const user = userEvent.setup();
      const { dialog, input } = await openMoveDialog(user, 2);
      expect(input).toHaveValue(3);
      await user.clear(input);
      await user.type(input, "1");
      await user.click(within(dialog).getByRole("button", { name: "Move" }));

      await waitFor(() => {
        expect(moveSpy).toHaveBeenCalledWith(
          "never_gonna",
          playlistID,
          mango,
          2,
          0,
          1
        );
      });
      expect(await getRenderedTitles()).toEqual(["Mango", "Zoo", "Alpha"]);
    });

    it("moves the right copy when a recording is in the playlist twice", async () => {
      const apiService = new APIService("api.example.org");
      const moveSpy = jest
        .spyOn(apiService, "movePlaylistItem")
        .mockResolvedValue(200);
      renderMovePlaylist(
        [
          makeTrack(zoo, "Zoo"),
          makeTrack(alpha, "Alpha"),
          makeTrack(zoo, "Zoo"),
        ],
        apiService
      );
      const user = userEvent.setup();
      const dialog = await enterPosition(user, "2");
      await user.click(within(dialog).getByRole("button", { name: "Move" }));

      await waitFor(() => {
        expect(moveSpy).toHaveBeenCalledWith(
          "never_gonna",
          playlistID,
          zoo,
          2,
          1,
          1
        );
      });
      expect(await getRenderedTitles()).toEqual(["Zoo", "Zoo", "Alpha"]);
    });

    it("does not allow invalid positions or call the API for the same position", async () => {
      const apiService = new APIService("api.example.org");
      const moveSpy = jest
        .spyOn(apiService, "movePlaylistItem")
        .mockResolvedValue(200);
      renderMovePlaylist(
        [
          makeTrack(zoo, "Zoo"),
          makeTrack(alpha, "Alpha"),
          makeTrack(mango, "Mango"),
        ],
        apiService
      );
      const user = userEvent.setup();
      const { dialog, input } = await openMoveDialog(user, 2);
      const moveButton = within(dialog).getByRole("button", { name: "Move" });
      const expectDisabledFor = async (position: string) => {
        await user.clear(input);
        if (position) {
          await user.type(input, position);
        }
        expect(moveButton).toBeDisabled();
      };

      await expectDisabledFor("0");
      await expectDisabledFor("4");
      await expectDisabledFor("1.5");
      await expectDisabledFor("-1");
      await expectDisabledFor("");
      await user.clear(input);

      await user.type(input, "3");
      await user.click(moveButton);
      await waitFor(() => {
        expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
      });
      expect(moveSpy).not.toHaveBeenCalled();
      expect(await getRenderedTitles()).toEqual(["Zoo", "Alpha", "Mango"]);
    });

    it("keeps the order when the move fails", async () => {
      const apiService = new APIService("api.example.org");
      jest
        .spyOn(apiService, "movePlaylistItem")
        .mockRejectedValue(new Error("Could not move"));
      renderMovePlaylist(
        [
          makeTrack(zoo, "Zoo"),
          makeTrack(alpha, "Alpha"),
          makeTrack(mango, "Mango"),
        ],
        apiService
      );
      const user = userEvent.setup();
      const dialog = await enterPosition(user, "1");
      await user.click(within(dialog).getByRole("button", { name: "Move" }));

      expect(await screen.findByText("Could not move")).toBeInTheDocument();
      expect(await getRenderedTitles()).toEqual(["Zoo", "Alpha", "Mango"]);
    });

    it("only shows the option to people who can edit the playlist", async () => {
      const user = userEvent.setup();
      renderMovePlaylist(
        [makeTrack(zoo, "Zoo"), makeTrack(alpha, "Alpha")],
        new APIService("api.example.org"),
        "someone_else"
      );
      const listens = await screen.findAllByTestId("listen");
      await user.click(
        within(listens[0]).getByRole("button", { name: "More actions" })
      );
      expect(
        within(listens[0]).queryByRole("menuitem", {
          name: "Move to position",
        })
      ).not.toBeInTheDocument();
    });
  });
});

describe("syncShuffledTracksWithPlaylist", () => {
  const track = (mbid: string, title: string): JSPFTrack => ({
    identifier: [`https://musicbrainz.org/recording/${mbid}`],
    title,
    creator: "Artist",
  });
  const a1 = track("aaaaaaaa-0000-4000-8000-000000000000", "A");
  const a2 = track("aaaaaaaa-0000-4000-8000-000000000000", "A again");
  const b = track("bbbbbbbb-0000-4000-8000-000000000000", "B");
  const c = track("cccccccc-0000-4000-8000-000000000000", "C");

  it("keeps the shuffled order, drops removed tracks and appends added ones", () => {
    expect(syncShuffledTracksWithPlaylist([c, a1, b], [a1, b, c])).toEqual([
      c,
      a1,
      b,
    ]);
    expect(syncShuffledTracksWithPlaylist([c, a1, b], [a1, c])).toEqual([
      c,
      a1,
    ]);
  });

  it("keeps each occurrence of a recording that is in the playlist twice", () => {
    expect(syncShuffledTracksWithPlaylist([b, a1], [a1, b, a2])).toEqual([
      b,
      a1,
      a2,
    ]);
    expect(syncShuffledTracksWithPlaylist([a2, b, a1], [a1, b])).toEqual([
      a1,
      b,
    ]);
  });
});
