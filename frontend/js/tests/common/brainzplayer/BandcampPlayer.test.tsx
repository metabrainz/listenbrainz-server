import * as React from "react";
import { act, render } from "@testing-library/react";
import BandcampPlayer from "../../../src/common/brainzplayer/BandcampPlayer";
import GlobalAppContext, {
  defaultGlobalContext,
} from "../../../src/utils/GlobalAppContext";
import { searchBandcampTrack } from "../../../src/utils/bandcamp";

const auth = { username: "fan", md5_auth_token: "token", salt: "salt" };
const track = {
  id: "track&1",
  title: "Song",
  artist: "Artist",
  album: "Album",
  albumId: "album1",
  duration: 180,
  coverArt: "cover1",
};
const props = {
  playerPaused: false,
  onPlayerPausedChange: jest.fn(),
  onProgressChange: jest.fn(),
  onDurationChange: jest.fn(),
  onTrackInfoChange: jest.fn(),
  onTrackEnd: jest.fn(),
  onTrackNotFound: jest.fn(),
  handleError: jest.fn(),
  handleWarning: jest.fn(),
  handleSuccess: jest.fn(),
  onInvalidateDataSource: jest.fn(),
};
const result = (songs: unknown[]) => ({
  ok: true,
  json: async () => ({ songs }),
});

function mount() {
  const ref = React.createRef<BandcampPlayer>();
  const view = render(
    <GlobalAppContext.Provider
      value={{ ...defaultGlobalContext, bandcampAuth: auth }}
    >
      <BandcampPlayer ref={ref} {...props} />
    </GlobalAppContext.Provider>
  );
  return { player: ref.current!, ...view };
}

beforeEach(() => {
  jest.clearAllMocks();
  global.fetch = jest.fn();
});

test("searches through ListenBrainz without sending credentials and rejects unrelated tracks", async () => {
  (fetch as jest.Mock)
    .mockResolvedValueOnce(result([{ ...track, artist: "Other Artist" }]))
    .mockResolvedValueOnce(result([track]));
  const controller = new AbortController();
  expect(
    await searchBandcampTrack("Song", "Artist", controller.signal)
  ).toEqual(track);
  expect(fetch).toHaveBeenNthCalledWith(
    1,
    "/settings/music-services/bandcamp/search/",
    {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: "Song Artist" }),
      signal: controller.signal,
    }
  );
  expect(JSON.parse((fetch as jest.Mock).mock.calls[1][1].body)).toEqual({
    query: "Song",
  });
});

test("recognizes authentication errors from the search proxy", async () => {
  (fetch as jest.Mock).mockResolvedValue({ ok: false, status: 401 });
  await expect(
    searchBandcampTrack("Song", "Artist", new AbortController().signal)
  ).rejects.toMatchObject({ status: 401 });
});

test("plays directly without a CORS audio requirement and reports playback events", async () => {
  (fetch as jest.Mock).mockResolvedValue(result([track]));
  const { player } = mount();
  const audio = player.audioRef.current!;
  expect(audio.hasAttribute("crossorigin")).toBe(false);
  audio.play = jest.fn().mockResolvedValue(undefined);
  await act(async () => {
    await player.playListen({ title: "Song", creator: "Artist" } as JSPFTrack);
  });
  expect(audio.play).toHaveBeenCalled();
  expect(audio.hasAttribute("crossorigin")).toBe(false);
  const url = new URL(audio.src);
  expect(url.pathname).toBe("/api/subsonic/rest/stream.view");
  expect(url.searchParams.get("id")).toBe("track&1");
  expect(player.getTrackWebUrl()).not.toContain("token");
  audio.dispatchEvent(new Event("ended"));
  expect(props.onTrackEnd).toHaveBeenCalledTimes(1);
  player.seekToPositionMs(10000);
  expect(audio.currentTime).toBe(10);
});

test("does not start playback or advance the queue after a pending search is stopped", async () => {
  let resolve!: (value: any) => void;
  (fetch as jest.Mock).mockReturnValue(
    new Promise((done) => {
      resolve = done;
    })
  );
  const { player } = mount();
  const audio = player.audioRef.current!;
  audio.play = jest.fn().mockResolvedValue(undefined);
  await act(async () => {
    const pending = player.playListen({
      title: "Song",
      creator: "Artist",
    } as JSPFTrack);
    player.stop();
    resolve(result([track]));
    await pending;
  });
  expect(audio.play).not.toHaveBeenCalled();
  expect(props.onTrackNotFound).not.toHaveBeenCalled();
});

test("network errors fall back to another source", async () => {
  (fetch as jest.Mock).mockRejectedValue(new TypeError("Failed to fetch"));
  const { player } = mount();
  await act(async () => {
    await player.playListen({ title: "Song", creator: "Artist" } as JSPFTrack);
  });
  expect(props.handleError).toHaveBeenCalled();
  expect(props.onTrackNotFound).toHaveBeenCalledTimes(1);
});

test("requires all credentials and safely encodes media IDs", () => {
  expect(BandcampPlayer.hasPermissions({ ...auth, salt: "" })).toBe(false);
  const { player } = mount();
  const url = new URL(player.getStreamURL("id&u=other"));
  expect(url.searchParams.get("id")).toBe("id&u=other");
  expect(url.searchParams.get("u")).toBe("fan");
});
