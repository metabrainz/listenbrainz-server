import * as React from "react";
import { act, render, waitFor } from "@testing-library/react";
import QobuzPlayer from "../../../src/common/brainzplayer/QobuzPlayer";
import APIService from "../../../src/utils/APIService";
import RecordingFeedbackManager from "../../../src/utils/RecordingFeedbackManager";
import GlobalAppContext, {
  GlobalAppContextT,
} from "../../../src/utils/GlobalAppContext";
import {
  currentDataSourceNameAtom,
  store,
} from "../../../src/common/brainzplayer/BrainzPlayerAtoms";

const apiService = new APIService("foo");

const defaultContext: GlobalAppContextT = {
  APIService: apiService,
  websocketsUrl: "",
  youtubeAuth: {} as YoutubeUser,
  spotifyAuth: {} as SpotifyUser,
  currentUser: { name: "Fnord", auth_token: "lb-token" } as ListenBrainzUser,
  qobuzAuth: { connected: true },
  recordingFeedbackManager: new RecordingFeedbackManager(apiService, {
    name: "Fnord",
  }),
};

const defaultProps = {
  volume: 100,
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

const listen: Listen = {
  listened_at: 0,
  track_metadata: {
    artist_name: "Test Artist",
    track_name: "Test Song",
    additional_info: { isrc: "USABC1234567" },
  },
};

const qobuzTrack: QobuzTrack = {
  id: 1234,
  title: "Test Song",
  artist: "Test Artist",
  album: "Test Album",
  duration: 180,
};

function mountPlayer(context: GlobalAppContextT = defaultContext) {
  const playerRef = React.createRef<QobuzPlayer>();
  render(
    <GlobalAppContext.Provider value={context}>
      <QobuzPlayer {...defaultProps} ref={playerRef} />
    </GlobalAppContext.Provider>
  );
  return playerRef;
}

describe("QobuzPlayer", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.restoreAllMocks();
    store.set(currentDataSourceNameAtom, "qobuz");
    jest
      .spyOn(window.HTMLMediaElement.prototype, "play")
      .mockResolvedValue(undefined);
  });

  describe("hasPermissions", () => {
    it("requires a connected Qobuz account", () => {
      expect(QobuzPlayer.hasPermissions({ connected: true })).toBe(true);
      expect(QobuzPlayer.hasPermissions({})).toBe(false);
      expect(QobuzPlayer.hasPermissions(undefined)).toBe(false);
    });
  });

  describe("isListenFromThisService", () => {
    it("matches on the music service or a Qobuz track URL", () => {
      expect(
        QobuzPlayer.isListenFromThisService({
          ...listen,
          track_metadata: {
            ...listen.track_metadata,
            additional_info: { music_service: "qobuz.com" },
          },
        })
      ).toBe(true);
      expect(
        QobuzPlayer.isListenFromThisService({
          ...listen,
          track_metadata: {
            ...listen.track_metadata,
            additional_info: {
              origin_url: "https://open.qobuz.com/track/1234",
            },
          },
        })
      ).toBe(true);
      expect(QobuzPlayer.isListenFromThisService(listen)).toBe(false);
    });

    it("extracts the track ID from a Qobuz URL", () => {
      expect(
        QobuzPlayer.getQobuzTrackIDFromListen({
          ...listen,
          track_metadata: {
            ...listen.track_metadata,
            additional_info: {
              origin_url: "https://www.qobuz.com/fr-fr/track/98765",
            },
          },
        })
      ).toBe("98765");
    });
  });

  it("searches Qobuz and plays the stream URL", async () => {
    const searchSpy = jest
      .spyOn(apiService, "searchQobuzTrack")
      .mockResolvedValue(qobuzTrack);
    const streamSpy = jest
      .spyOn(apiService, "getQobuzStreamUrl")
      .mockResolvedValue({ url: "https://stream.example/file.flac" });

    const playerRef = mountPlayer();
    await act(async () => {
      await playerRef.current!.playListen(listen);
    });

    expect(searchSpy).toHaveBeenCalledWith(
      "lb-token",
      "Test Song",
      "Test Artist",
      "USABC1234567",
      expect.anything()
    );
    expect(streamSpy).toHaveBeenCalledWith("lb-token", 1234, expect.anything());
    expect(playerRef.current!.audioRef.current!.src).toBe(
      "https://stream.example/file.flac"
    );
    expect(window.HTMLMediaElement.prototype.play).toHaveBeenCalled();
  });

  it("calls onTrackNotFound when Qobuz has no match", async () => {
    jest.spyOn(apiService, "searchQobuzTrack").mockResolvedValue(null);
    const streamSpy = jest.spyOn(apiService, "getQobuzStreamUrl");

    const playerRef = mountPlayer();
    await act(async () => {
      await playerRef.current!.playListen(listen);
    });

    expect(defaultProps.onTrackNotFound).toHaveBeenCalled();
    expect(streamSpy).not.toHaveBeenCalled();
  });

  it("invalidates the data source when the Qobuz session expired", async () => {
    const error: any = new Error("Your Qobuz session has expired");
    error.response = { status: 401 };
    jest.spyOn(apiService, "searchQobuzTrack").mockRejectedValue(error);

    const playerRef = mountPlayer();
    await act(async () => {
      await playerRef.current!.playListen(listen);
    });

    await waitFor(() =>
      expect(defaultProps.onInvalidateDataSource).toHaveBeenCalled()
    );
    expect(defaultProps.onTrackNotFound).not.toHaveBeenCalled();
  });
});
