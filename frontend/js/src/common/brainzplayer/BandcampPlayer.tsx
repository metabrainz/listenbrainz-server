import { get } from "lodash";
import { faBandcamp } from "@fortawesome/free-brands-svg-icons";
import {
  BANDCAMP_SUBSONIC_URL,
  BandcampTrack,
  hasBandcampCredentials,
  searchBandcampTrack,
} from "../../utils/bandcamp";
import SubsonicPlayer from "./SubsonicPlayer";

export default class BandcampPlayer extends SubsonicPlayer {
  static hasPermissions = hasBandcampCredentials;

  static isListenFromThisService(listen: Listen | JSPFTrack): boolean {
    const service = get(listen, "track_metadata.additional_info.music_service");
    return (
      typeof service === "string" &&
      /^(https?:\/\/)?(www\.)?bandcamp(\.com)?\/?$/i.test(service)
    );
  }

  public name = "bandcamp";
  public serviceLabel = "Bandcamp";
  public icon = faBandcamp;
  public iconColor = "#1da0c3";

  getUser = (): SubsonicUser | undefined => {
    const user = this.context.bandcampAuth;
    if (!hasBandcampCredentials(user)) return undefined;
    return {
      ...user,
      username: user!.username!,
      instance_url: BANDCAMP_SUBSONIC_URL,
    };
  };

  searchTrack = (title: string, artist: string, signal: AbortSignal) =>
    searchBandcampTrack(title, artist, signal);

  getStreamURL = (id: string): string => {
    const auth = this.getAuthParams();
    if (!auth) throw new Error("Bandcamp is not connected.");
    return this.subsonicURL(
      BANDCAMP_SUBSONIC_URL,
      "stream",
      auth,
      { id },
      ".view"
    );
  };

  getTrackArtworkUrl = (track?: BandcampTrack): string | null => {
    if (!track?.coverArt) return null;
    const auth = this.getAuthParams();
    if (!auth) return null;
    return this.subsonicURL(
      BANDCAMP_SUBSONIC_URL,
      "getCoverArt",
      auth,
      { id: track.coverArt },
      ".view"
    );
  };

  // Subsonic song IDs aren't public Bandcamp track URLs.
  getTrackWebUrl = (): string => "https://bandcamp.com/";

  // Browser media playback does not need JavaScript access to the audio bytes.
  setAudioSrc = (audio: HTMLAudioElement, src: string): void => {
    audio.removeAttribute("crossorigin");
    // eslint-disable-next-line no-param-reassign
    audio.src = src;
  };
}
