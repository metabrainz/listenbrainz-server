import * as React from "react";
import { get as _get, isString, throttle as _throttle } from "lodash";
import { Link } from "react-router";
import { faQobuz } from "../icons/faQobuz";
import {
  DataSourceProps,
  DataSourceType,
  DataSourceTypes,
} from "./BrainzPlayer";
import { getArtistName, getTrackName } from "../../utils/utils";
import GlobalAppContext from "../../utils/GlobalAppContext";
import { dataSourcesInfo } from "../../settings/brainzplayer/BrainzPlayerSettings";
import { currentDataSourceNameAtom, store } from "./BrainzPlayerAtoms";

export type QobuzPlayerState = {
  currentTrack?: QobuzTrack;
};

export type QobuzPlayerProps = DataSourceProps;

const QOBUZ_TRACK_URL_REGEX = /qobuz\.com\/(?:[a-z]{2}-[a-z]{2}\/)?track\/(\d+)/i;

/**
 * Plays tracks from the user's Qobuz subscription.
 * Qobuz has no browser SDK: the ListenBrainz API searches Qobuz and returns
 * a short-lived stream URL (signed server-side) that we play in an <audio> element.
 */
export default class QobuzPlayer
  extends React.Component<QobuzPlayerProps, QobuzPlayerState>
  implements DataSourceType {
  static contextType = GlobalAppContext;

  static hasPermissions = (qobuzUser?: QobuzUser) => {
    return Boolean(qobuzUser?.connected);
  };

  static isListenFromThisService(listen: Listen | JSPFTrack): boolean {
    const musicService = _get(
      listen,
      "track_metadata.additional_info.music_service"
    );
    const originURL = _get(listen, "track_metadata.additional_info.origin_url");
    return (
      (isString(musicService) &&
        musicService.toLowerCase().includes("qobuz")) ||
      (isString(originURL) && QOBUZ_TRACK_URL_REGEX.test(originURL))
    );
  }

  static getQobuzTrackIDFromListen(
    listen: Listen | JSPFTrack
  ): string | undefined {
    const originURL = _get(listen, "track_metadata.additional_info.origin_url");
    if (!isString(originURL)) {
      return undefined;
    }
    return QOBUZ_TRACK_URL_REGEX.exec(originURL)?.[1];
  }

  public name = "qobuz";
  public domainName = "qobuz.com";
  public icon = faQobuz;
  public iconColor = dataSourcesInfo.qobuz.color;

  audioRef: React.RefObject<HTMLAudioElement>;
  declare context: React.ContextType<typeof GlobalAppContext>;

  abortController: AbortController | null = null;
  debouncedOnTrackEnd: () => void;

  constructor(props: QobuzPlayerProps) {
    super(props);
    this.state = { currentTrack: undefined };
    this.audioRef = React.createRef();
    this.debouncedOnTrackEnd = _throttle(this.handleTrackEnd, 700, {
      leading: true,
      trailing: false,
    });
  }

  componentDidMount(): void {
    this.setupAudioListeners();
    this.updateVolume();
  }

  componentDidUpdate(prevProps: DataSourceProps) {
    const { volume } = this.props;
    if (prevProps.volume !== volume) {
      this.updateVolume();
    }
  }

  componentWillUnmount(): void {
    this.cleanupAudioListeners();
    this.abortController?.abort();
  }

  setupAudioListeners = (): void => {
    const audioElement = this.audioRef.current;
    if (!audioElement) return;
    audioElement.addEventListener("loadedmetadata", this.onLoadedMetadata);
    audioElement.addEventListener("timeupdate", this.onTimeUpdate);
    audioElement.addEventListener("play", this.onPlay);
    audioElement.addEventListener("pause", this.onPause);
    audioElement.addEventListener("ended", this.debouncedOnTrackEnd);
    audioElement.addEventListener("error", this.onError);
    audioElement.addEventListener("canplay", this.updateTrackInfo);
  };

  cleanupAudioListeners = (): void => {
    const audioElement = this.audioRef.current;
    if (!audioElement) return;
    audioElement.removeEventListener("loadedmetadata", this.onLoadedMetadata);
    audioElement.removeEventListener("timeupdate", this.onTimeUpdate);
    audioElement.removeEventListener("play", this.onPlay);
    audioElement.removeEventListener("pause", this.onPause);
    audioElement.removeEventListener("ended", this.debouncedOnTrackEnd);
    audioElement.removeEventListener("error", this.onError);
    audioElement.removeEventListener("canplay", this.updateTrackInfo);
  };

  onLoadedMetadata = (event: Event): void => {
    const { onDurationChange } = this.props;
    const { currentTrack } = this.state;
    const audioElement = event.target as HTMLAudioElement;
    if (currentTrack?.duration) {
      onDurationChange(currentTrack.duration * 1000);
    } else if (Number.isFinite(audioElement.duration)) {
      onDurationChange(Math.round(audioElement.duration * 1000));
    }
  };

  onTimeUpdate = (event: Event): void => {
    const { onProgressChange } = this.props;
    const audioElement = event.target as HTMLAudioElement;
    onProgressChange(audioElement.currentTime * 1000);
  };

  onPlay = (): void => {
    const { onPlayerPausedChange } = this.props;
    onPlayerPausedChange(false);
  };

  onPause = (): void => {
    const { onPlayerPausedChange } = this.props;
    onPlayerPausedChange(true);
  };

  handleTrackEnd = (): void => {
    const { onTrackEnd } = this.props;
    onTrackEnd();
  };

  onError = (event: Event): void => {
    const { handleError, onTrackNotFound } = this.props;
    const audioElement = event.target as HTMLAudioElement;
    // Ignore errors from an empty source, e.g. after stop()
    if (!audioElement.getAttribute("src")) {
      return;
    }
    let errorMessage = "Audio playback error";
    if (audioElement.error) {
      const errorMessages: Record<number, string> = {
        [audioElement.error.MEDIA_ERR_ABORTED]: "Audio playback was aborted",
        [audioElement.error.MEDIA_ERR_NETWORK]: "Network error during playback",
        [audioElement.error.MEDIA_ERR_DECODE]: "Audio decoding error",
        [audioElement.error.MEDIA_ERR_SRC_NOT_SUPPORTED]:
          "Audio format not supported by your browser",
      };
      errorMessage =
        errorMessages[audioElement.error.code] || "Unknown audio error";
    }
    handleError(errorMessage, "Qobuz playback error");
    onTrackNotFound();
  };

  getTrackWebUrl = (track: QobuzTrack): string => {
    return `https://open.qobuz.com/track/${track.id}`;
  };

  updateTrackInfo = (): void => {
    const { onTrackInfoChange } = this.props;
    const { currentTrack } = this.state;
    if (!currentTrack) return;

    const artwork: MediaImage[] = currentTrack.image
      ? [{ src: currentTrack.image, sizes: "600x600", type: "image/jpeg" }]
      : [];
    onTrackInfoChange(
      currentTrack.title,
      this.getTrackWebUrl(currentTrack),
      currentTrack.artist,
      currentTrack.album,
      artwork
    );
  };

  playListen = async (listen: Listen | JSPFTrack): Promise<void> => {
    const { handleWarning, onTrackNotFound } = this.props;
    const { APIService, currentUser } = this.context;

    this.abortController?.abort();
    const abortController = new AbortController();
    this.abortController = abortController;
    const { signal } = abortController;

    if (!currentUser?.auth_token) {
      onTrackNotFound();
      return;
    }

    const trackName = getTrackName(listen);
    const artistName = getArtistName(listen);
    const isrc = _get(listen, "track_metadata.additional_info.isrc");
    const qobuzTrackID = QobuzPlayer.getQobuzTrackIDFromListen(listen);

    if (!qobuzTrackID && !trackName && !artistName && !isrc) {
      handleWarning(
        "We are missing a track title and artist name to search on Qobuz",
        "Not enough info to search on Qobuz"
      );
      onTrackNotFound();
      return;
    }

    try {
      let track: QobuzTrack | null;
      if (qobuzTrackID) {
        track = {
          id: Number(qobuzTrackID),
          title: trackName,
          artist: artistName,
          album: _get(listen, "track_metadata.release_name", ""),
        };
      } else {
        track = await APIService.searchQobuzTrack(
          currentUser.auth_token,
          trackName,
          artistName,
          isString(isrc) ? isrc : undefined,
          signal
        );
      }
      if (signal.aborted || abortController !== this.abortController) {
        return;
      }
      if (!track) {
        onTrackNotFound();
        return;
      }

      const stream = await APIService.getQobuzStreamUrl(
        currentUser.auth_token,
        track.id,
        signal
      );
      if (signal.aborted || abortController !== this.abortController) {
        return;
      }

      this.setState({ currentTrack: track });
      const audioElement = this.audioRef.current;
      if (!audioElement) {
        onTrackNotFound();
        return;
      }
      audioElement.src = stream.url;
      await audioElement.play();
    } catch (error) {
      if (error?.name === "AbortError" || signal.aborted) {
        return;
      }
      this.handleRequestError(error);
    }
  };

  handleRequestError = (error: any): void => {
    const { handleError, onTrackNotFound, onInvalidateDataSource } = this.props;
    if (error?.response?.status === 401) {
      onInvalidateDataSource(
        this as DataSourceTypes,
        <span>
          Please{" "}
          <Link to="/settings/music-services/details/">
            re-connect your Qobuz account
          </Link>
        </span>
      );
      return;
    }
    handleError(error?.message ?? error, "Error playing from Qobuz");
    onTrackNotFound();
  };

  togglePlay = async (): Promise<void> => {
    const audioElement = this.audioRef.current;
    if (!audioElement) return;
    try {
      if (audioElement.paused) {
        await audioElement.play();
      } else {
        audioElement.pause();
      }
    } catch (error) {
      const { handleError, onTrackNotFound } = this.props;
      handleError(error.message, "Qobuz playback error");
      onTrackNotFound();
    }
  };

  pause = (): void => {
    const audioElement = this.audioRef.current;
    if (audioElement && !audioElement.paused) {
      audioElement.pause();
    }
  };

  stop = (): void => {
    this.abortController?.abort();
    this.pause();
  };

  seekToPositionMs = (msTimecode: number): void => {
    const audioElement = this.audioRef.current;
    if (audioElement) {
      audioElement.currentTime = msTimecode / 1000;
    }
  };

  canSearchAndPlayTracks = (): boolean => {
    const { qobuzAuth } = this.context;
    return QobuzPlayer.hasPermissions(qobuzAuth);
  };

  datasourceRecordsListens = (): boolean => {
    return false;
  };

  updateVolume = (): void => {
    const { volume = 100 } = this.props;
    const audioElement = this.audioRef.current;
    if (audioElement) {
      const safeVolume = Number.isFinite(volume) ? volume : 100;
      audioElement.volume = safeVolume / 100;
    }
  };

  render() {
    const { currentTrack } = this.state;
    const isCurrentDataSource =
      store.get(currentDataSourceNameAtom) === this.name;
    return (
      <div
        className={`qobuz-player ${!isCurrentDataSource ? "hidden" : ""}`}
        data-testid="qobuz-player"
      >
        {/* No crossOrigin attribute: the Qobuz CDN does not send CORS headers */}
        <audio ref={this.audioRef} preload="metadata">
          <track kind="captions" />
        </audio>
        {currentTrack?.image && (
          <div>
            <img
              alt="coverart"
              className="img-fluid"
              src={currentTrack.image}
            />
          </div>
        )}
      </div>
    );
  }
}
