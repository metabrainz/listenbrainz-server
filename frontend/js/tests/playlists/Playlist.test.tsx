import * as React from "react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import PlaylistPage, {
  syncShuffledTracksWithPlaylist,
} from "../../src/playlists/Playlist";
import APIService from "../../src/utils/APIService";
import * as playlistPageProps from "../__mocks__/playlistPageProps.json";
import { MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION } from "../../src/playlists/utils";
import {
  ambientQueueAtom,
  store,
} from "../../src/common/brainzplayer/BrainzPlayerAtoms";
import {
  renderWithProviders,
  textContentMatcher,
} from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper } from "../test-react-query";

jest.mock("../../src/utils/SearchTrackOrMBID");

jest.unmock("react-toastify");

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

  it("deletes the clicked duplicate track by its playlist index", async () => {
    const duplicateTrack = (title: string): JSPFTrack => ({
      identifier:
        "https://musicbrainz.org/recording/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
      title,
      creator: "Same Artist",
      extension: {
        "https://musicbrainz.org/doc/jspf#track": {
          added_by: "tester",
          added_at: "2026-01-01T00:00:00Z",
        },
      },
    });

    const playlistWithDuplicates: JSPFObject = {
      playlist: {
        creator: "tester",
        identifier:
          "https://listenbrainz.org/playlist/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        date: "2026-01-01T00:00:00Z",
        title: "Duplicate tracks playlist",
        track: [
          duplicateTrack("Track A"),
          duplicateTrack("Track B"),
          duplicateTrack("Track A"),
        ],
        extension: {
          [MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION]: {
            public: true,
            collaborators: [],
          },
        },
      },
    };
    playlistWithDuplicates.playlist.track[1].identifier =
      "https://musicbrainz.org/recording/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";

    const apiService = new APIService("");
    const deleteSpy = jest
      .spyOn(apiService, "deletePlaylistItems")
      .mockResolvedValue(200);

    const duplicateRouter = createMemoryRouter(
      [
        {
          path: "/playlist/:playlistID/",
          element: <PlaylistPage />,
          loader: () => ({
            playlist: playlistWithDuplicates,
            coverArtGridOptions: [],
            coverArt: null,
          }),
        },
      ],
      {
        initialEntries: ["/playlist/duplicate-test/"],
      }
    );

    renderWithProviders(
      <RouterProvider router={duplicateRouter} />,
      {
        APIService: apiService,
        currentUser: { id: 1, name: "tester", auth_token: "token" },
      },
      { wrapper: ReactQueryWrapper },
      false
    );

    await screen.findByTestId("playlist");

    const user = userEvent.setup();
    const listens = await screen.findAllByTestId("listen");
    expect(listens).toHaveLength(3);

    await user.click(
      within(listens[2]).getByRole("button", { name: /more actions/i })
    );
    await user.click(
      within(listens[2]).getByRole("menuitem", {
        name: /remove from playlist/i,
      })
    );

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith(
        "token",
        "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        2
      );
    });
  });

  const makePlaylistTrack = (
    recordingMBID: string,
    title: string
  ): JSPFTrack => ({
    identifier: `https://musicbrainz.org/recording/${recordingMBID}`,
    title,
    creator: "Same Artist",
    extension: {
      "https://musicbrainz.org/doc/jspf#track": {
        added_by: "tester",
        added_at: "2026-01-01T00:00:00Z",
      },
    },
  });

  const makeEditablePlaylist = (
    title: string,
    tracks: JSPFTrack[]
  ): JSPFObject => ({
    playlist: {
      creator: "tester",
      identifier:
        "https://listenbrainz.org/playlist/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
      date: "2026-01-01T00:00:00Z",
      title,
      track: tracks,
      extension: {
        [MUSICBRAINZ_JSPF_PLAYLIST_EXTENSION]: {
          public: true,
          collaborators: [],
        },
      },
    },
  });

  const getRenderedTrackTitles = async (knownTitles: string[]) => {
    const listens = await screen.findAllByTestId("listen");
    return listens.map((listen) => {
      return (
        knownTitles.find((title) => within(listen).queryByText(title)) ?? null
      );
    });
  };

  it("keeps the other duplicate in the ambient queue when removing one occurrence", async () => {
    store.set(ambientQueueAtom, []);

    const trackA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    const trackB = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    let playlistData = makeEditablePlaylist("Ambient queue duplicates", [
      makePlaylistTrack(trackA, "Track A"),
      makePlaylistTrack(trackB, "Track B"),
      makePlaylistTrack(trackA, "Track A"),
    ]);

    const apiService = new APIService("");
    jest
      .spyOn(apiService, "deletePlaylistItems")
      .mockImplementation(async () => {
        playlistData = makeEditablePlaylist("Ambient queue duplicates", [
          makePlaylistTrack(trackA, "Track A"),
          makePlaylistTrack(trackB, "Track B"),
        ]);
        return 200;
      });

    const playlistRouter = createMemoryRouter(
      [
        {
          path: "/playlist/:playlistID/",
          element: <PlaylistPage />,
          loader: () => ({
            playlist: playlistData,
            coverArtGridOptions: [],
            coverArt: null,
          }),
        },
      ],
      {
        initialEntries: ["/playlist/duplicate-test/"],
      }
    );

    renderWithProviders(
      <RouterProvider router={playlistRouter} />,
      {
        APIService: apiService,
        currentUser: { id: 1, name: "tester", auth_token: "token" },
      },
      { wrapper: ReactQueryWrapper },
      false
    );

    await screen.findByTestId("playlist");
    await waitFor(() => {
      expect(store.get(ambientQueueAtom)).toHaveLength(3);
    });

    const queueLengths: number[] = [];
    const unsubscribe = store.sub(ambientQueueAtom, () => {
      queueLengths.push(store.get(ambientQueueAtom).length);
    });

    try {
      const user = userEvent.setup();
      const listens = await screen.findAllByTestId("listen");
      await user.click(
        within(listens[2]).getByRole("button", { name: /more actions/i })
      );
      await user.click(
        within(listens[2]).getByRole("menuitem", {
          name: /remove from playlist/i,
        })
      );

      await waitFor(async () => {
        expect(await getRenderedTrackTitles(["Track A", "Track B"])).toEqual([
          "Track A",
          "Track B",
        ]);
      });

      expect(queueLengths).not.toContain(1);
      expect(
        store
          .get(ambientQueueAtom)
          .map((item) => item.track_metadata?.track_name)
      ).toEqual(["Track A", "Track B"]);
    } finally {
      unsubscribe();
    }
  });

  it("keeps the remaining shuffled order after removing a duplicate track", async () => {
    const randomSpy = jest.spyOn(Math, "random").mockReturnValue(0);
    const trackA = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa";
    const trackB = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb";
    let playlistData = makeEditablePlaylist("Shuffled duplicates", [
      makePlaylistTrack(trackA, "Track A1"),
      makePlaylistTrack(trackA, "Track A2"),
      makePlaylistTrack(trackB, "Track B"),
    ]);

    const apiService = new APIService("");
    const deleteSpy = jest
      .spyOn(apiService, "deletePlaylistItems")
      .mockImplementation(async () => {
        playlistData = makeEditablePlaylist("Shuffled duplicates", [
          makePlaylistTrack(trackA, "Track A1"),
          makePlaylistTrack(trackB, "Track B"),
        ]);
        return 200;
      });

    const playlistRouter = createMemoryRouter(
      [
        {
          path: "/playlist/:playlistID/",
          element: <PlaylistPage />,
          loader: () => ({
            playlist: playlistData,
            coverArtGridOptions: [],
            coverArt: null,
          }),
        },
      ],
      {
        initialEntries: ["/playlist/duplicate-test/"],
      }
    );

    renderWithProviders(
      <RouterProvider router={playlistRouter} />,
      {
        APIService: apiService,
        currentUser: { id: 1, name: "tester", auth_token: "token" },
      },
      { wrapper: ReactQueryWrapper },
      false
    );

    try {
      await screen.findByTestId("playlist");

      const user = userEvent.setup();
      await user.selectOptions(screen.getByRole("combobox"), "Shuffle");

      expect(
        await getRenderedTrackTitles(["Track A1", "Track A2", "Track B"])
      ).toEqual(["Track A2", "Track B", "Track A1"]);

      const listens = await screen.findAllByTestId("listen");
      await user.click(
        within(listens[0]).getByRole("button", { name: /more actions/i })
      );
      await user.click(
        within(listens[0]).getByRole("menuitem", {
          name: /remove from playlist/i,
        })
      );

      await waitFor(() => {
        expect(deleteSpy).toHaveBeenCalledWith(
          "token",
          "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
          trackA,
          1
        );
      });

      await waitFor(async () => {
        expect(
          await getRenderedTrackTitles(["Track A1", "Track A2", "Track B"])
        ).toEqual(["Track B", "Track A1"]);
      });
    } finally {
      randomSpy.mockRestore();
    }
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
