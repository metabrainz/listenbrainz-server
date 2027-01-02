import { IconDefinition } from "@fortawesome/fontawesome-svg-core";
import * as React from "react";
import { throttle as _throttle } from "lodash";
import { Link } from "react-router";
import { DataSourceProps, DataSourceType } from "./BrainzPlayer";
import { getArtistName, getTrackName } from "../../utils/utils";
import GlobalAppContext from "../../utils/GlobalAppContext";
import { currentDataSourceNameAtom, store } from "./BrainzPlayerAtoms";

export type SubsonicPlayerState = {
  currentTrack?: SubsonicTrack;
};

export default abstract class SubsonicPlayer
  extends React.Component<DataSourceProps, SubsonicPlayerState>
  implements DataSourceType {
  static contextType = GlobalAppContext;
  public domainName = false;
  protected audioCrossOrigin: "anonymous" | undefined = "anonymous";

  audioRef: React.RefObject<HTMLAudioElement>;
  declare context: React.ContextType<typeof GlobalAppContext>;

  debouncedOnTrackEnd: () => void;
  abortController: AbortController | null = null;

  constructor(props: DataSourceProps) {
    super(props);
    this.state = {
      currentTrack: undefined,
    };
    this.audioRef = React.createRef();

    this.debouncedOnTrackEnd = _throttle(this.handleTrackEnd, 700, {
      leading: true,
      trailing: false,
    });
  }

  async componentDidMount(): Promise<void> {
    if (this.canSearchAndPlayTracks()) {
      this.setupAudioListeners();
    }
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
    if (this.abortController) {
      this.abortController.abort();
    }
  }

  abstract getTrackWebUrl: (track: SubsonicTrack) => string;
  abstract getUser: () => SubsonicUser | undefined;
  pause = () => {
    if (!this.audioRef?.current?.paused) {
      this.audioRef?.current?.pause();
    }
  };

  stop = () => {
    this.abortController?.abort();
    this.abortController = null;
    this.pause();
  };

  setupAudioListeners = (): void => {
    const audioElement = this.audioRef.current;
    if (!audioElement) return;

    audioElement.addEventListener("loadedmetadata", this.onLoadedMetadata);
    audioElement.addEventListener("timeupdate", this.onTimeUpdate);
    audioElement.addEventListener("play", this.onPlay);
    audioElement.addEventListener("pause", this.onPause);
    audioElement.addEventListener("ended", this.onTrackEnd);
    audioElement.addEventListener("error", this.onError);
    audioElement.addEventListener("canplay", this.onCanPlay);

    this.updateVolume();
  };

  cleanupAudioListeners = (): void => {
    const audioElement = this.audioRef.current;
    if (!audioElement) return;

    audioElement.removeEventListener("loadedmetadata", this.onLoadedMetadata);
    audioElement.removeEventListener("timeupdate", this.onTimeUpdate);
    audioElement.removeEventListener("play", this.onPlay);
    audioElement.removeEventListener("pause", this.onPause);
    audioElement.removeEventListener("ended", this.onTrackEnd);
    audioElement.removeEventListener("error", this.onError);
    audioElement.removeEventListener("canplay", this.onCanPlay);
  };

  onLoadedMetadata = (event: Event): void => {
    const { onDurationChange } = this.props;
    const { currentTrack } = this.state;
    const audioElement = event.target as HTMLAudioElement;
    if (currentTrack?.duration) {
      onDurationChange(currentTrack.duration * 1000);
    } else {
      // fallback: Use browser duration but round it to avoid floating point errors
      onDurationChange(Math.round(audioElement.duration * 1000));
    }
  };

  onTimeUpdate = (event: Event): void => {
    const { onProgressChange } = this.props;
    const audioElement = event.target as HTMLAudioElement;
    onProgressChange(audioElement.currentTime * 1000);
  };

  onPlay = (event: Event): void => {
    const { onPlayerPausedChange } = this.props;
    onPlayerPausedChange(false);
  };

  onPause = (event: Event): void => {
    const { onPlayerPausedChange } = this.props;
    onPlayerPausedChange(true);
  };

  onTrackEnd = (event: Event): void => {
    const { onTrackEnd } = this.props;
    onTrackEnd();
  };

  handleTrackEnd = (): void => {
    const { onTrackEnd } = this.props;
    onTrackEnd();
  };

  onError = (event: Event): void => {
    const { handleError, onTrackNotFound } = this.props;
    const audioElement = event.target as HTMLAudioElement;

    let errorMessage = "Audio playback error";
    if (audioElement.error) {
      const errorCode = audioElement.error.code;
      const errorMessages: Record<number, string> = {
        [audioElement.error.MEDIA_ERR_ABORTED]: "Audio playback was aborted",
        [audioElement.error.MEDIA_ERR_NETWORK]: "Network error during playback",
        [audioElement.error.MEDIA_ERR_DECODE]: "Audio decoding error",
        [audioElement.error.MEDIA_ERR_SRC_NOT_SUPPORTED]:
          "Audio format not supported",
      };
      errorMessage = errorMessages[errorCode] || "Unknown audio error";
    }

    handleError(errorMessage, `${this.serviceLabel} playback error`);
    onTrackNotFound();
  };

  onCanPlay = (event: Event): void => {
    const { currentTrack } = this.state;
    if (currentTrack) {
      this.updateTrackInfo();
    }
  };

  getTrackArtworkUrl = (track?: SubsonicTrack): string | null => {
    if (!track?.albumId) return null;

    const instanceURL = this.getInstanceURL();
    const authParams = this.getAuthParams();

    if (!authParams) return null;

    return this.subsonicURL(instanceURL, "getCoverArt", authParams, {
      id: track.albumId,
    });
  };

  updateTrackInfo = (): void => {
    const { onTrackInfoChange } = this.props;
    const { currentTrack } = this.state;

    if (!currentTrack) return;

    const artworkUrl = this.getTrackArtworkUrl(currentTrack);
    const artwork: MediaImage[] = artworkUrl
      ? [
          {
            src: artworkUrl,
            sizes: "500x500",
            type: "image/jpeg",
          },
        ]
      : [];

    onTrackInfoChange(
      currentTrack.title,
      this.getTrackWebUrl(currentTrack),
      currentTrack.artist || "",
      currentTrack.album || "",
      artwork
    );
  };

  playListen = async (
    listen: Listen | JSPFTrack,
    streamingUrl?: string
  ): Promise<void> => {
    if (this.abortController) {
      this.abortController.abort();
    }
    // Create new AbortController for this search to prevent race conditions
    this.abortController = new AbortController();
    const searchController = this.abortController;

    // Match listens against the connected collection by title and artist.
    await this.searchAndPlayTrack(
      listen,
      this.abortController.signal,
      searchController
    );
  };

  getInstanceURL = (): string => {
    const user = this.getUser();
    if (!user?.instance_url) {
      throw new Error(
        `No ${this.serviceLabel} instance URL available - user not connected`
      );
    }

    let instanceURL = user.instance_url;
    if (instanceURL.endsWith("/")) {
      instanceURL = instanceURL.slice(0, -1);
    }

    return instanceURL;
  };

  getAuthParams = (): SubsonicAuthParams | null => {
    const user = this.getUser();
    if (!user?.username || !user.md5_auth_token || !user.salt) {
      return null;
    }
    return {
      u: user.username,
      t: user.md5_auth_token,
      s: user.salt,
      v: "1.16.1",
      c: "listenbrainz",
      f: "json",
    };
  };

  getAuthParamsString = (): string => {
    const params = this.getAuthParams();
    if (!params) {
      return "";
    }
    return new URLSearchParams(params).toString();
  };

  protected subsonicURL = (
    baseURL: string,
    method: string,
    auth: SubsonicAuthParams,
    params: Record<string, string> = {},
    suffix = ""
  ): string => {
    const query = new URLSearchParams({ ...params, ...auth });
    return `${baseURL}/rest/${method}${suffix}?${query}`;
  };

  getStreamURL = (trackId: string): string => {
    const instanceURL = this.getInstanceURL();
    const authParams = this.getAuthParams();

    if (!authParams) return "";

    return this.subsonicURL(instanceURL, "stream", authParams, { id: trackId });
  };

  searchAndPlayTrack = async (
    listen: Listen | JSPFTrack,
    signal: AbortSignal,
    searchController: AbortController
  ): Promise<void> => {
    const trackName = getTrackName(listen);
    const artistName = getArtistName(listen);
    const { handleError, handleWarning, onTrackNotFound } = this.props;

    if (!trackName && !artistName) {
      handleWarning(
        `We are missing a track title and artist name to search on ${this.serviceLabel}`,
        `Not enough info to search on ${this.serviceLabel}`
      );
      onTrackNotFound();
      return;
    }

    try {
      const authParams = this.getAuthParamsString();

      // Check if authentication is available
      if (!authParams) {
        handleWarning(
          `${this.serviceLabel} authentication not available. Please check your connection.`,
          "Authentication Error"
        );
        onTrackNotFound();
        return;
      }

      const track = await this.searchTrack(trackName, artistName, signal);

      // Check if returned controller is still active
      // Handles the case where the search has failed before the abort signal is sent
      if (searchController !== this.abortController) {
        return;
      }

      if (track) {
        this.setState({ currentTrack: track });
        const audioElement = this.audioRef.current;
        if (audioElement) {
          const streamUrl = this.getStreamURL(track.id);
          this.setAudioSrc(audioElement, streamUrl);
          await audioElement.play();
          return;
        }
      }

      if (signal.aborted) {
        return;
      }

      onTrackNotFound();
    } catch (errorObject) {
      if (
        signal.aborted ||
        searchController !== this.abortController ||
        errorObject.name === "AbortError"
      ) {
        return;
      }

      if (errorObject.status === 401) {
        this.handleAuthenticationError();
        return;
      }
      handleError(
        errorObject.message ?? errorObject,
        `Error searching on ${this.serviceLabel}`
      );
      onTrackNotFound();
    }
  };

  handleAuthenticationError = (): void => {
    const { onInvalidateDataSource } = this.props;

    onInvalidateDataSource(
      this,
      <span>
        Please{" "}
        <Link to="/settings/music-services/details/">
          re-connect your {this.serviceLabel} account
        </Link>
      </span>
    );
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
      handleError(error.message, `${this.serviceLabel} playback error`);
      onTrackNotFound();
    }
  };

  seekToPositionMs = (msTimecode: number): void => {
    const audioElement = this.audioRef.current;
    if (audioElement) {
      audioElement.currentTime = msTimecode / 1000;
    }
  };

  canSearchAndPlayTracks = (): boolean => {
    const user = this.getUser();
    return Boolean(this.getAuthParams() && user?.instance_url);
  };

  datasourceRecordsListens = (): boolean => {
    return false; // record listens
  };

  setAudioSrc = (audioElement: HTMLAudioElement, src: string): void => {
    // eslint-disable-next-line no-param-reassign
    audioElement.src = src;
  };

  updateVolume = (): void => {
    const { volume = 100 } = this.props;
    const audioElement = this.audioRef.current;
    if (audioElement) {
      const safeVolume = Number.isFinite(volume) ? volume : 100;
      audioElement.volume = safeVolume / 100;
    }
  };

  pauseAudio = (): void => {
    const audioElement = this.audioRef.current;
    if (audioElement) {
      audioElement.pause();
    }
  };

  abstract searchTrack: (
    trackName: string,
    artistName: string,
    signal: AbortSignal
  ) => Promise<SubsonicTrack | null>;

  abstract name: string;
  abstract serviceLabel: string;
  abstract icon: IconDefinition;
  abstract iconColor: string;

  render() {
    const { currentTrack } = this.state;
    const artworkUrl = this.getTrackArtworkUrl(currentTrack);
    const isCurrentDataSource =
      store.get(currentDataSourceNameAtom) === this.name;

    return (
      <div
        className={`${this.name}-player ${
          !isCurrentDataSource ? "hidden" : ""
        }`}
        data-testid={`${this.name}-player`}
      >
        <audio
          ref={this.audioRef}
          crossOrigin={this.audioCrossOrigin}
          preload="metadata"
        >
          <track kind="captions" />
        </audio>
        {artworkUrl && (
          <div>
            <img alt="coverart" className="img-fluid" src={artworkUrl} />
          </div>
        )}
      </div>
    );
  }
}
