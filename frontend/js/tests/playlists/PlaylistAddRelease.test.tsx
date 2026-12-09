import * as React from "react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import NiceModal from "@ebay/nice-modal-react";
import { toast } from "react-toastify";
import PlaylistPage from "../../src/playlists/Playlist";
import APIService from "../../src/utils/APIService";
import * as playlistPageProps from "../__mocks__/playlistPageProps.json";
import { renderWithProviders } from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper } from "../test-react-query";

const { playlist } = playlistPageProps;

const RELEASE_MBID = "76df3287-6cda-33eb-8e9a-044b5e15ffdd";
const RELEASE_GROUP_MBID = "f5093c06-23e3-404f-aeaa-40f72885ee3a";
const INPUT_PLACEHOLDER = "Track name, or track/release URL or MBID";

const makeTrack = (index: number) => ({
  id: `track-${index}`,
  position: (index % 60) + 1,
  number: String((index % 60) + 1),
  title: `Song ${index}`,
  "artist-credit": [
    { name: "Some Artist", joinphrase: "", artist: { id: "artist-1" } },
  ],
  recording: {
    id: `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
  },
});

// Two media with 120 tracks in total, to cover multi-disc releases and batching
const release = {
  id: RELEASE_MBID,
  title: "Big Box Set",
  media: [
    { position: 1, tracks: Array.from({ length: 60 }, (_, i) => makeTrack(i)) },
    {
      position: 2,
      tracks: Array.from({ length: 60 }, (_, i) => makeTrack(i + 60)),
    },
  ],
};

const apiService = new APIService("api.example.org");

// Like the errors thrown by APIService.checkStatus
const lookupError = (status: number) =>
  Object.assign(new Error(`HTTP Error ${status}`), {
    response: { status },
  });

// The album search waits 1.5s before looking anything up
jest.setTimeout(30000);
const WAIT = { timeout: 10000 };

const renderPlaylist = () => {
  const router = createMemoryRouter(
    [
      {
        path: "/playlist/:playlistID/",
        element: (
          <NiceModal.Provider>
            <PlaylistPage />
          </NiceModal.Provider>
        ),
        loader: () => ({ playlist: JSON.parse(JSON.stringify(playlist)) }),
      },
    ],
    { initialEntries: ["/playlist/123"] }
  );
  renderWithProviders(
    <RouterProvider router={router} />,
    {
      APIService: apiService,
      currentUser: { name: playlist.playlist.creator, auth_token: "token" },
    },
    { wrapper: ReactQueryWrapper },
    false
  );
};

const paste = async (text: string) => {
  const user = userEvent.setup();
  await user.click(await screen.findByPlaceholderText(INPUT_PLACEHOLDER));
  await user.paste(text);
};

const clickAdd = async (count: number) => {
  await userEvent.click(
    await screen.findByRole("button", { name: `Add ${count} tracks` }, WAIT)
  );
};

// Close the dialog, as NiceModal keeps open ones between tests
const clickClose = async () => {
  await userEvent.click(
    screen.getAllByRole("button", { name: "Close" }).slice(-1)[0]
  );
};

describe("PlaylistPage: adding an album", () => {
  let lookupRelease: jest.SpyInstance;
  let addItems: jest.SpyInstance;
  let lookupRecording: jest.SpyInstance;

  beforeEach(() => {
    lookupRelease = jest
      .spyOn(apiService, "lookupMBRelease")
      .mockResolvedValue(release as any);
    addItems = jest
      .spyOn(apiService, "addPlaylistItems")
      .mockResolvedValue(200);
    lookupRecording = jest
      .spyOn(apiService, "lookupMBRecording")
      .mockRejectedValue(lookupError(404));
  });

  const sentTitles = () =>
    addItems.mock.calls
      .flatMap((call) => call[2] as JSPFTrack[])
      .map((track) => track.title);

  it.each([
    `https://musicbrainz.org/release/${RELEASE_MBID}`,
    `https://listenbrainz.org/release/${RELEASE_MBID}`,
  ])("shows the track list and adds all in batches for %s", async (url) => {
    renderPlaylist();
    await paste(url);
    await clickAdd(120);

    await waitFor(() => expect(addItems).toHaveBeenCalledTimes(2));
    expect(addItems.mock.calls[0][2]).toHaveLength(100);
    expect(addItems.mock.calls[1][2]).toHaveLength(20);
    expect(sentTitles()).toEqual(
      Array.from({ length: 120 }, (_, i) => `Song ${i}`)
    );
    expect(lookupRecording).not.toHaveBeenCalled();
  });

  it("only adds the ticked tracks that are not already there", async () => {
    const existingMBID = ([] as string[])
      .concat(playlist.playlist.track[0].identifier)[0]
      .replace("https://musicbrainz.org/recording/", "");
    lookupRelease.mockResolvedValue({
      ...release,
      media: [
        {
          position: 1,
          tracks: [
            makeTrack(1),
            { ...makeTrack(2), recording: { id: existingMBID } },
            makeTrack(3),
            makeTrack(4),
          ],
        },
      ],
    } as any);
    renderPlaylist();
    await paste(`https://musicbrainz.org/release/${RELEASE_MBID}`);
    await screen.findByText("Song 4", {}, WAIT);
    // Checkboxes: the whole disc, then Song 1 to Song 4. Untick "Song 3"
    await userEvent.click(screen.getAllByRole("checkbox")[3]);
    await clickAdd(3);

    await waitFor(() => expect(addItems).toHaveBeenCalledTimes(1));
    expect(sentTitles()).toEqual(["Song 1", "Song 4"]);
  });

  it("opens the track list for a bare release MBID", async () => {
    renderPlaylist();
    await paste(RELEASE_MBID);

    await screen.findByRole("button", { name: "Add 120 tracks" }, WAIT);
    expect(lookupRecording).toHaveBeenCalled();
    await clickClose();
  });

  it.each([
    ["429", lookupError(429)],
    ["503", lookupError(503)],
    ["a timeout", new TypeError("Failed to fetch")],
  ])("shows an error instead of the track list on %s", async (_, error) => {
    const toastError = jest.spyOn(toast, "error");
    lookupRecording.mockRejectedValue(error);
    renderPlaylist();
    await paste(RELEASE_MBID);

    await waitFor(() => expect(toastError).toHaveBeenCalled(), WAIT);
    expect(lookupRelease).not.toHaveBeenCalled();
    expect(screen.queryByText("Add album")).not.toBeInTheDocument();
  });

  it("lists the editions for an album link", async () => {
    jest.spyOn(apiService, "lookupMBReleaseGroup").mockResolvedValue({
      "artist-credit": [{ name: "Some Artist", joinphrase: "" }],
      releases: [{ id: RELEASE_MBID, title: "Big Box Set" }],
    } as any);
    renderPlaylist();
    await paste(`https://listenbrainz.org/album/${RELEASE_GROUP_MBID}`);

    await screen.findByRole("option", { name: /Big Box Set/ }, WAIT);
    expect(addItems).not.toHaveBeenCalled();
    await clickClose();
  });

  it("keeps the disc order after a disc is unticked and ticked again", async () => {
    lookupRelease.mockResolvedValue({
      ...release,
      media: [
        { position: 1, tracks: [makeTrack(0), makeTrack(1)] },
        { position: 2, tracks: [makeTrack(60), makeTrack(61)] },
      ],
    } as any);
    renderPlaylist();
    await paste(`https://musicbrainz.org/release/${RELEASE_MBID}`);
    await screen.findByText("Song 61", {}, WAIT);
    const firstDisc = screen.getAllByTitle(
      "select/deselect all tracks from this medium"
    )[0];
    await userEvent.click(firstDisc);
    await userEvent.click(firstDisc);
    await clickAdd(4);

    await waitFor(() => expect(addItems).toHaveBeenCalledTimes(1));
    expect(sentTitles()).toEqual(["Song 0", "Song 1", "Song 60", "Song 61"]);
  });

  it("adds nothing when the track list is closed", async () => {
    renderPlaylist();
    await paste(`https://musicbrainz.org/release/${RELEASE_MBID}`);
    await screen.findByText("Song 0", {}, WAIT);
    await clickClose();

    expect(addItems).not.toHaveBeenCalled();
  });
});
