import * as React from "react";
import { union } from "lodash";
import {
  faSpotify,
  faBandcamp,
  faApple,
  faSoundcloud,
  faYoutube,
} from "@fortawesome/free-brands-svg-icons";
import { Helmet } from "react-helmet";
import { Link } from "react-router";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { toast } from "react-toastify";
import { ReactSortable } from "react-sortablejs";
import { faGripLines } from "@fortawesome/free-solid-svg-icons";
import { hasBandcampCredentials } from "../../utils/bandcamp";
import Switch from "../../components/Switch";
import Tooltip from "../../components/Tooltip";
import GlobalAppContext from "../../utils/GlobalAppContext";
import SpotifyPlayer from "../../common/brainzplayer/SpotifyPlayer";
import SoundcloudPlayer from "../../common/brainzplayer/SoundcloudPlayer";
import FunkwhalePlayer from "../../common/brainzplayer/FunkwhalePlayer";
import { hasNotificationPermission } from "../../notifications/Notifications";
import AppleMusicPlayer from "../../common/brainzplayer/AppleMusicPlayer";
import Card from "../../components/Card";
import faInternetArchive from "../../common/icons/faInternetArchive";
import faFunkwhale from "../../common/icons/faFunkwhale";
import { faNavidrome } from "../../common/icons/faNavidrome";
import YouTubeLogo from "../../common/icons/YouTubeLogo";
import useAutoSave from "../../hooks/useAutoSave";

export const dataSourcesInfo = {
  youtube: {
    name: "YouTube",
    icon: faYoutube,
    color: "#FF0000",
  },
  spotify: {
    name: "Spotify",
    icon: faSpotify,
    color: "#1DB954",
  },
  soundcloud: {
    name: "SoundCloud",
    icon: faSoundcloud,
    color: "#FF8800",
  },
  appleMusic: {
    name: "Apple Music",
    icon: faApple,
    color: "var(--lb-brand-apple)",
  },
  internetArchive: {
    name: "Internet Archive",
    icon: faInternetArchive,
    color: "#6c757d",
  },
  funkwhale: {
    name: "Funkwhale",
    icon: faFunkwhale,
    color: "#009FE3",
  },
  bandcamp: {
    name: "Bandcamp",
    icon: faBandcamp,
    color: "#1da0c3",
  },
  navidrome: {
    name: "Navidrome",
    icon: faNavidrome,
    color: "#0084ff",
  },
} as const;

export type DataSourceKey = keyof typeof dataSourcesInfo;
type DataSourceInfo = typeof dataSourcesInfo[keyof typeof dataSourcesInfo];

export const defaultDataSourcesPriority = [
  "spotify",
  "appleMusic",
  "soundcloud",
  "funkwhale",
  "navidrome",
  "bandcamp",
  "youtube",
  "internetArchive",
] as DataSourceKey[];

const getLoginFirstTooltipTrigger = (
  disableTooltip: boolean
): ("hover" | "focus")[] => (disableTooltip ? [] : ["hover", "focus"]);

function BrainzPlayerSettings() {
  const {
    spotifyAuth,
    soundcloudAuth,
    appleAuth,
    funkwhaleAuth,
    navidromeAuth,
    bandcampAuth,
    APIService,
    currentUser,
    userPreferences,
  } = React.useContext(GlobalAppContext);

  const [settings, setSettings] = React.useState<BrainzPlayerSettings>(() => ({
    youtubeEnabled: userPreferences?.brainzplayer?.youtubeEnabled ?? true,
    spotifyEnabled:
      userPreferences?.brainzplayer?.spotifyEnabled ??
      SpotifyPlayer.hasPermissions(spotifyAuth),
    soundcloudEnabled:
      userPreferences?.brainzplayer?.soundcloudEnabled ??
      SoundcloudPlayer.hasPermissions(soundcloudAuth),
    appleMusicEnabled:
      userPreferences?.brainzplayer?.appleMusicEnabled ??
      AppleMusicPlayer.hasPermissions(appleAuth),
    internetArchiveEnabled:
      userPreferences?.brainzplayer?.internetArchiveEnabled ?? true,
    funkwhaleEnabled:
      userPreferences?.brainzplayer?.funkwhaleEnabled ??
      FunkwhalePlayer.hasPermissions(funkwhaleAuth),
    bandcampEnabled:
      userPreferences?.brainzplayer?.bandcampEnabled ??
      hasBandcampCredentials(bandcampAuth),
    navidromeEnabled:
      userPreferences?.brainzplayer?.navidromeEnabled ??
      Boolean(navidromeAuth?.instance_url),
    brainzplayerEnabled:
      userPreferences?.brainzplayer?.brainzplayerEnabled ?? true,
    notificationsEnabled:
      userPreferences?.brainzplayer?.notificationsEnabled ?? true,
    dataSourcesPriority: union(
      userPreferences?.brainzplayer?.dataSourcesPriority ?? [],
      defaultDataSourcesPriority
    ),
  }));
  const {
    youtubeEnabled,
    spotifyEnabled,
    soundcloudEnabled,
    appleMusicEnabled,
    internetArchiveEnabled,
    funkwhaleEnabled,
    navidromeEnabled,
    bandcampEnabled = false,
    brainzplayerEnabled,
    notificationsEnabled,
    dataSourcesPriority,
  } = settings;

  const getDataSourcesPriorityList = React.useCallback(() => {
    const sortedList = dataSourcesPriority.map((id: DataSourceKey) => ({
      id,
      info: dataSourcesInfo[id],
    }));

    return sortedList as {
      id: DataSourceKey;
      info: DataSourceInfo;
    }[];
  }, [dataSourcesPriority]);

  const sortedList = getDataSourcesPriorityList();

  const saveSettings = React.useCallback(
    async (newSettings: BrainzPlayerSettings) => {
      if (!currentUser?.auth_token) {
        toast.error("You must be logged in to update your preferences");
        return;
      }

      await APIService.submitBrainzplayerPreferences(
        currentUser.auth_token,
        newSettings
      );

      // Update the global context values

      // eslint-disable-next-line react-hooks/exhaustive-deps
      if (userPreferences) {
        userPreferences.brainzplayer = newSettings;
      }
    },
    [APIService, currentUser?.auth_token, userPreferences]
  );

  const { triggerAutoSave } = useAutoSave<BrainzPlayerSettings>({
    delay: 3000,
    onSave: saveSettings,
  });
  // helper to update the next state from previous

  const updateSettings = React.useCallback(
    (updater: (prev: BrainzPlayerSettings) => BrainzPlayerSettings) => {
      setSettings((prev) => {
        const next = updater(prev);
        triggerAutoSave(next);
        return next;
      });
    },
    [triggerAutoSave]
  );
  const loginFirstTooltip = (
    <>
      You must login to this service in the &quot;Connect services&quot; section
      before using it.
    </>
  );

  return (
    <>
      <Helmet>
        <title>BrainzPlayer Settings</title>
      </Helmet>
      <h2 className="page-title">BrainzPlayer settings</h2>
      <p className="border-start bg-light border-info border-3 px-3 py-2 mb-3 fs-4">
        Changes are saved automatically.
      </p>
      <Switch
        id="enable-brainzplayer"
        value="brainzplayer"
        checked={brainzplayerEnabled}
        onChange={() =>
          updateSettings((prev) => ({
            ...prev,
            brainzplayerEnabled: !prev.brainzplayerEnabled,
          }))
        }
        switchLabel={
          <span
            className={`text-brand ${!brainzplayerEnabled ? "text-muted" : ""}`}
          >
            <span>Enable the player</span>
          </span>
        }
      />
      <details open={brainzplayerEnabled}>
        <summary>
          {!brainzplayerEnabled && (
            <p className="text-primary">
              <b>You will not be able to play any music on Listenbrainz</b>
            </p>
          )}
        </summary>
        <Switch
          id="enable-notifications"
          value="notifications"
          checked={notificationsEnabled}
          onChange={() => {
            // Prompt for OS/browser notification permission as soon as the
            // user opts in, rather than waiting for the next track change.
            if (!notificationsEnabled) {
              hasNotificationPermission();
            }
            updateSettings((prev) => ({
              ...prev,
              notificationsEnabled: !prev.notificationsEnabled,
            }));
          }}
          switchLabel={
            <span
              className={`text-brand ${
                !notificationsEnabled ? "text-muted" : ""
              }`}
            >
              <span>Show playback notifications</span>
            </span>
          }
        />
        <h3 className="mt-4">Play music with...</h3>
        <p>Choose which music services to use for playback in ListenBrainz.</p>

        <p>
          YouTube is enabled by default. For a better listening experience we
          recommend enabling another service.
        </p>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            spotifyEnabled || SpotifyPlayer.hasPermissions(spotifyAuth)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-spotify"
              disabled={
                !spotifyEnabled && !SpotifyPlayer.hasPermissions(spotifyAuth)
              }
              value="spotify"
              checked={spotifyEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  spotifyEnabled: !prev.spotifyEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !spotifyEnabled ? "text-muted" : ""
                  }`}
                >
                  <span>
                    <FontAwesomeIcon
                      icon={faSpotify}
                      color={
                        spotifyEnabled ? dataSourcesInfo.spotify.color : ""
                      }
                    />
                  </span>
                  <span>&nbsp;Spotify</span>
                </span>
              }
            />
            <br />
            <small>
              Spotify requires a premium account.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
              .
            </small>
          </div>
        </Tooltip>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            appleMusicEnabled || AppleMusicPlayer.hasPermissions(appleAuth)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-apple-music"
              value="apple-music"
              disabled={
                !appleMusicEnabled &&
                !AppleMusicPlayer.hasPermissions(appleAuth)
              }
              checked={appleMusicEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  appleMusicEnabled: !prev.appleMusicEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !appleMusicEnabled ? "text-muted" : ""
                  }`}
                >
                  <span>
                    <FontAwesomeIcon
                      icon={faApple}
                      color={
                        appleMusicEnabled
                          ? dataSourcesInfo.appleMusic.color
                          : ""
                      }
                    />
                  </span>
                  <span>&nbsp;Apple Music</span>
                </span>
              }
            />
            <br />
            <small>
              Apple Music requires a premium account.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
              . You will need to sign in every 6 months, as the authorization
              expires.
            </small>
          </div>
        </Tooltip>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            soundcloudEnabled || SoundcloudPlayer.hasPermissions(soundcloudAuth)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-soundcloud"
              value="soundcloud"
              disabled={
                !soundcloudEnabled &&
                !SoundcloudPlayer.hasPermissions(soundcloudAuth)
              }
              checked={soundcloudEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  soundcloudEnabled: !prev.soundcloudEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !soundcloudEnabled ? "text-muted" : ""
                  }`}
                >
                  <span className={soundcloudEnabled ? "text-success" : ""}>
                    <FontAwesomeIcon
                      icon={faSoundcloud}
                      color={
                        soundcloudEnabled
                          ? dataSourcesInfo.soundcloud.color
                          : ""
                      }
                    />
                  </span>
                  <span>&nbsp;SoundCloud</span>
                </span>
              }
            />
            <br />
            <small>
              SoundCloud requires a free account.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
            </small>
          </div>
        </Tooltip>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            funkwhaleEnabled || FunkwhalePlayer.hasPermissions(funkwhaleAuth)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-funkwhale"
              value="funkwhale"
              disabled={
                !funkwhaleEnabled &&
                !FunkwhalePlayer.hasPermissions(funkwhaleAuth)
              }
              checked={funkwhaleEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  funkwhaleEnabled: !prev.funkwhaleEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !funkwhaleEnabled ? "text-muted" : ""
                  }`}
                >
                  <span>
                    <FontAwesomeIcon
                      icon={faFunkwhale}
                      color={
                        funkwhaleEnabled ? dataSourcesInfo.funkwhale.color : ""
                      }
                    />
                  </span>
                  <span>&nbsp;Funkwhale</span>
                </span>
              }
            />
            <br />
            <small>
              Funkwhale is a federated audio platform. You will need to connect
              a Funkwhale instance.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
            </small>
          </div>
        </Tooltip>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            navidromeEnabled || Boolean(navidromeAuth?.instance_url)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-navidrome"
              value="navidrome"
              disabled={!navidromeEnabled && !navidromeAuth?.instance_url}
              checked={navidromeEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  navidromeEnabled: !prev.navidromeEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !navidromeEnabled ? "text-muted" : ""
                  }`}
                >
                  <span>
                    <FontAwesomeIcon
                      icon={faNavidrome}
                      color={
                        navidromeEnabled ? dataSourcesInfo.navidrome.color : ""
                      }
                    />
                  </span>
                  <span>&nbsp;Navidrome</span>
                </span>
              }
            />
            <br />
            <small>
              Navidrome is a self-hosted music streaming server. You will need
              to connect a Navidrome instance.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
            </small>
          </div>
        </Tooltip>
        <Tooltip
          id="login-first"
          delay={{ show: 0, hide: 500 }}
          trigger={getLoginFirstTooltipTrigger(
            bandcampEnabled || hasBandcampCredentials(bandcampAuth)
          )}
          tooltip={loginFirstTooltip}
        >
          <div className="mb-4">
            <Switch
              id="enable-bandcamp"
              value="bandcamp"
              disabled={
                !bandcampEnabled && !hasBandcampCredentials(bandcampAuth)
              }
              checked={bandcampEnabled}
              onChange={() =>
                updateSettings((prev) => ({
                  ...prev,
                  bandcampEnabled: !prev.bandcampEnabled,
                }))
              }
              switchLabel={
                <span
                  className={`text-brand ${
                    !bandcampEnabled ? "text-muted" : ""
                  }`}
                >
                  <span>
                    <FontAwesomeIcon
                      icon={faBandcamp}
                      color={
                        bandcampEnabled ? dataSourcesInfo.bandcamp.color : ""
                      }
                    />
                  </span>
                  <span>&nbsp;Bandcamp</span>
                </span>
              }
            />
            <br />
            <small>
              Play music from your Bandcamp collection using Subsonic
              credentials.
              <br />
              Sign in on the{" "}
              <Link to="/settings/music-services/details/">
                &quot;connect services&quot; page
              </Link>
            </small>
          </div>
        </Tooltip>
        <div className="mb-4">
          <Switch
            id="enable-youtube"
            value="youtube"
            checked={youtubeEnabled}
            onChange={() =>
              updateSettings((prev) => ({
                ...prev,
                youtubeEnabled: !prev.youtubeEnabled,
              }))
            }
            switchLabel={
              <span
                className={`text-brand ${!youtubeEnabled ? "text-muted" : ""}`}
              >
                <span className={youtubeEnabled ? "text-success" : ""}>
                  <YouTubeLogo
                    aria-hidden="true"
                    style={{
                      height: "1em",
                      opacity: youtubeEnabled ? 1 : 0.5,
                      verticalAlign: "-0.125em",
                      width: "1.4em",
                    }}
                  />
                </span>
                <span>&nbsp;YouTube</span>
              </span>
            }
          />
          <br />
          <small>
            YouTube does not require an account and is the default fallback.
            Search results from YouTube are often inaccurate.
            <br />
            By using YouTube you agree to be bound by the YouTube Terms of
            Service:
            <ul>
              <li>
                <a
                  href="https://www.youtube.com/t/terms"
                  target="_blank"
                  rel="noreferrer"
                >
                  Youtube Terms of Service
                </a>
              </li>
              <li>
                <a
                  href="https://policies.google.com/privacy"
                  target="_blank"
                  rel="noreferrer"
                >
                  Google Privacy Policy
                </a>
              </li>
            </ul>
          </small>
        </div>
        <div className="mb-4">
          <Switch
            id="enable-internet-archive"
            value="internetArchive"
            checked={internetArchiveEnabled}
            onChange={() =>
              updateSettings((prev) => ({
                ...prev,
                internetArchiveEnabled: !prev.internetArchiveEnabled,
              }))
            }
            switchLabel={
              <span
                className={`text-brand ${
                  !internetArchiveEnabled ? "text-muted" : ""
                }`}
              >
                <span>
                  <FontAwesomeIcon
                    icon={dataSourcesInfo.internetArchive.icon}
                    color={
                      internetArchiveEnabled
                        ? dataSourcesInfo.internetArchive.color
                        : ""
                    }
                  />
                </span>
                <span>&nbsp;Internet Archive</span>
              </span>
            }
          />
          <br />
          <small>
            Internet Archive is a free, public domain audio archive.
          </small>
        </div>
        <h3 className="mt-4">Music services priority</h3>
        <p>
          You have the option to adjust the priority of the music services. They
          will be used in the order you set here.
        </p>
        <p>Drag and drop the services to reorder them:</p>
        <ReactSortable
          list={sortedList}
          setList={(newState) => {
            updateSettings((prev) => ({
              ...prev,
              dataSourcesPriority: newState.map(
                (item: { id: DataSourceKey }) => item.id
              ),
            }));
          }}
          handle=".drag-handle"
        >
          {sortedList.map((item) => (
            <Card
              key={item.id}
              className="listen-card playlist-item-card"
              style={{ maxWidth: "900px" }}
            >
              <div className="main-content text-brand">
                <span className="drag-handle text-muted">
                  <FontAwesomeIcon icon={faGripLines} />
                </span>
                <span>
                  {item.id === "youtube" ? (
                    <YouTubeLogo
                      aria-hidden="true"
                      style={{
                        height: "1em",
                        verticalAlign: "-0.125em",
                        width: "1.4em",
                      }}
                    />
                  ) : (
                    <FontAwesomeIcon
                      icon={item.info?.icon}
                      color={item.info?.color}
                    />
                  )}
                </span>
                <span>&nbsp;{item.info?.name}</span>
              </div>
            </Card>
          ))}
        </ReactSortable>
      </details>
    </>
  );
}

export default BrainzPlayerSettings;
