import { get as _get, isString } from "lodash";
import { faNavidrome } from "../icons/faNavidrome";
import { searchForNavidromeTrack } from "../../utils/utils";
import { dataSourcesInfo } from "../../settings/brainzplayer/BrainzPlayerSettings";
import SubsonicPlayer from "./SubsonicPlayer";

export default class NavidromePlayer extends SubsonicPlayer {
  static hasPermissions = (user?: NavidromeUser) =>
    Boolean(user?.md5_auth_token && user?.instance_url);

  static isListenFromThisService(listen: Listen | JSPFTrack): boolean {
    const service = _get(
      listen,
      "track_metadata.additional_info.music_service"
    );
    return isString(service) && service.toLowerCase().includes("navidrome");
  }

  public name = "navidrome";
  public serviceLabel = "Navidrome";
  public icon = faNavidrome;
  public iconColor = dataSourcesInfo.navidrome.color;

  getTrackWebUrl = (track: NavidromeTrack): string => {
    try {
      const instanceURL = this.getInstanceURL();

      // Link to the album page where the song appears instead
      if (track.albumId) {
        return `${instanceURL}/#/album/${track.albumId}/show`;
      }

      // Fallback to song list if no album ID is available
      return `${instanceURL}/#/song`;
    } catch (error) {
      // Fallback to empty string if we can't construct the URL
      return "";
    }
  };

  getUser = () => this.context.navidromeAuth;

  // Retain these public helpers for callers of the Navidrome player.
  getNavidromeInstanceURL = () => this.getInstanceURL();
  getNavidromeStreamUrl = (trackId: string) => this.getStreamURL(trackId);

  searchTrack = (trackName: string, artistName: string, signal: AbortSignal) =>
    searchForNavidromeTrack(
      this.getInstanceURL(),
      this.getAuthParamsString(),
      trackName,
      artistName,
      signal
    );
}
