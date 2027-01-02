import * as React from "react";

import { capitalize } from "lodash";
import { useLoaderData, Link } from "react-router";
import { toast } from "react-toastify";
import { Helmet } from "react-helmet";
import { Accordion } from "react-bootstrap";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { ToastMsg } from "../../../notifications/Notifications";
import ServicePermissionButton from "./components/ExternalServiceButton";
import LFMMusicServicePermissions from "./components/LFMMusicServicePermissions";
import MusicServiceCard from "./components/MusicServiceCard";

import {
  authorizeWithAppleMusic,
  loadAppleMusicKit,
  setupAppleMusicKit,
} from "../../../common/brainzplayer/AppleMusicPlayer";
import GlobalAppContext from "../../../utils/GlobalAppContext";
import {
  EmailVerificationRequiredAlert,
  EmailVerificationRequiredToastMessage,
} from "../../../utils/emailVerification";
import { dataSourcesInfo } from "../../brainzplayer/BrainzPlayerSettings";

type MusicServicesLoaderData = {
  user_has_email: boolean;
  current_spotify_permissions: string;
  current_critiquebrainz_permissions: string;
  current_soundcloud_permissions: string;
  current_apple_permissions: string;
  current_lastfm_permissions: string;
  current_funkwhale_permission: string;
  current_navidrome_permissions: string;
  current_qobuz_permissions?: string;
  qobuz_available?: boolean;
  qobuz_oauth_available?: boolean;
  current_lastfm_settings?: {
    external_user_id?: string;
    latest_listened_at?: string;
  };
  current_librefm_permissions: string;
  current_librefm_settings?: {
    external_user_id?: string;
    latest_listened_at?: string;
  };
  current_navidrome_settings?: {
    instance_url?: string;
    username?: string;
  };
};

export default function MusicServices() {
  const {
    spotifyAuth,
    soundcloudAuth,
    critiquebrainzAuth,
    currentUser,
    funkwhaleAuth,
    navidromeAuth,
    qobuzAuth,
    APIService,
  } = React.useContext(GlobalAppContext);

  const loaderData = useLoaderData() as MusicServicesLoaderData;
  const userHasEmail = loaderData.user_has_email;

  const { appleAuth } = React.useContext(GlobalAppContext);

  const [permissions, setPermissions] = React.useState({
    spotify: loaderData.current_spotify_permissions,
    critiquebrainz: loaderData.current_critiquebrainz_permissions,
    soundcloud: loaderData.current_soundcloud_permissions,
    appleMusic: loaderData.current_apple_permissions,
    lastfm: loaderData.current_lastfm_permissions,
    funkwhale: loaderData.current_funkwhale_permission,
    navidrome: loaderData.current_navidrome_permissions,
    qobuz: loaderData.current_qobuz_permissions ?? "disable",
    librefm: loaderData.current_librefm_permissions,
  } as Record<string, string>);
  const isConnected = (service: string | null | undefined): boolean => {
    if (!service) return false;
    const permission = permissions[service];
    return Boolean(
      permission &&
        permission !== "disabled" &&
        permission !== "disable" &&
        permission.trim() !== ""
    );
  };

  const [navidromeIsEditing, setNavidromeIsEditing] = React.useState(false);
  const [navidromeEditValues, setNavidromeEditValues] = React.useState({
    hostUrl: navidromeAuth?.instance_url || "",
    username: navidromeAuth?.username || "",
  });

  const navidromeEditButtonClass =
    permissions.navidrome !== "listen"
      ? "btn-default"
      : (navidromeIsEditing && "btn-success") || "btn-warning";

  const showEmailRequiredError = React.useCallback(() => {
    toast.error(
      <ToastMsg
        title="Email verification required"
        message={
          <EmailVerificationRequiredToastMessage action="connecting a service" />
        }
      />
    );
  }, []);

  const handlePermissionChange = async (
    serviceName: string,
    newValue: string
  ) => {
    if (!userHasEmail && newValue !== "disable") {
      showEmailRequiredError();
      return;
    }

    try {
      const fetchUrl = `/settings/music-services/${serviceName}/disconnect/`;
      let fetchBody;
      const fetchHeaders: Record<string, string> = {
        "Content-Type": "application/json",
      };

      if (serviceName === "funkwhale" && newValue === "disable") {
        fetchBody = undefined;
        fetchHeaders.Authorization = `Token ${currentUser?.auth_token}`;
      } else if (serviceName === "navidrome" && newValue === "disable") {
        fetchBody = undefined;
        fetchHeaders.Authorization = `Token ${currentUser?.auth_token}`;
      } else {
        fetchBody = JSON.stringify({ action: newValue });
      }

      const response = await fetch(fetchUrl, {
        method: "POST",
        body: fetchBody,
        headers: fetchHeaders,
      });

      if (newValue === "disable") {
        toast.success(
          <ToastMsg
            title="Success"
            message={`${capitalize(
              serviceName
            )} integration has been disabled.`}
          />
        );

        setPermissions((prevState) => ({
          ...prevState,
          [serviceName]: newValue,
        }));
        switch (serviceName) {
          case "spotify":
            if (spotifyAuth) {
              spotifyAuth.access_token = undefined;
              spotifyAuth.permission = [];
            }
            break;
          case "soundcloud":
            if (soundcloudAuth) soundcloudAuth.access_token = undefined;
            break;
          case "critiquebrainz":
            if (critiquebrainzAuth) critiquebrainzAuth.access_token = undefined;
            break;
          // lastfm and librefm state is now managed in the LFMMusicServicePermissions component
          case "funkwhale":
            if (funkwhaleAuth) {
              funkwhaleAuth.access_token = undefined;
            }
            break;
          case "navidrome":
            if (navidromeAuth) {
              navidromeAuth.md5_auth_token = undefined;
              navidromeAuth.salt = undefined;
            }
            break;
          case "qobuz":
            if (qobuzAuth) qobuzAuth.connected = false;
            break;
          default:
            break;
        }
        return;
      }

      const data = await response.json();
      const { url } = data;

      window.location.href = url;
    } catch (error) {
      toast.error(
        <ToastMsg
          title="Error"
          message={`Failed to change permissions for ${capitalize(
            serviceName
          )}`}
        />
      );
    }
  };

  const handleAppleMusicPermissionChange = async (
    serviceName: string,
    action: string
  ) => {
    if (!userHasEmail && action !== "disable") {
      showEmailRequiredError();
      return;
    }

    try {
      await loadAppleMusicKit();
      const musicKitInstance = await setupAppleMusicKit(
        appleAuth?.developer_token
      );
      // Delete or recreate the user in the database for this external service
      const response = await fetch(
        `/settings/music-services/apple/disconnect/`,
        {
          method: "POST",
          body: JSON.stringify({ action }),
          headers: {
            "Content-Type": "application/json",
          },
        }
      );
      if (action === "disable") {
        await musicKitInstance.unauthorize();
        (appleAuth as AppleMusicUser).music_user_token = undefined;
        toast.success(
          <ToastMsg
            title="Success"
            message="Apple Music integration has been disabled."
          />
        );
      } else {
        // authorizeWithAppleMusic also sends the token to the server
        const newToken = await authorizeWithAppleMusic(musicKitInstance);
        if (newToken) {
          // We know appleAuth is not undefined because we needed the developer_token
          // it contains in order to authorize the user successfully
          (appleAuth as AppleMusicUser).music_user_token = newToken;
        }
        toast.success(
          <ToastMsg
            title="Success"
            message="You are now logged in to Apple Music."
          />
        );
      }

      setPermissions((prevState) => ({
        ...prevState,
        appleMusic: action,
      }));
    } catch (error) {
      console.debug(error);
      toast.error(
        <ToastMsg
          title="Error"
          message={`Failed to change permissions for Apple Music:${error.toString()}`}
        />
      );
    }
  };

  const handleFunkwhaleConnect = async (
    evt: React.FormEvent<HTMLFormElement>
  ) => {
    evt.preventDefault();
    if (!userHasEmail) {
      showEmailRequiredError();
      return;
    }

    try {
      const formData = new FormData(evt.currentTarget);
      const hostUrl = formData.get("funkwhaleHostUrl") as string;

      if (!hostUrl) {
        throw Error("Funkwhale server URL is required");
      }

      const response = await fetch(
        `/settings/music-services/funkwhale/connect/`,
        {
          method: "POST",
          body: JSON.stringify({
            host_url: hostUrl,
          }),
          headers: {
            "Content-Type": "application/json",
            Authorization: `Token ${currentUser?.auth_token}`,
          },
        }
      );

      let data;
      const contentType = response.headers.get("content-type");
      if (contentType && contentType.includes("application/json")) {
        data = await response.json();
      } else {
        throw Error("Server returned non-JSON response");
      }

      if (response.ok) {
        if (data.url) {
          // Store host URL in global context before redirect
          if (funkwhaleAuth) {
            funkwhaleAuth.instance_url = hostUrl;
          }
          // Redirect to Funkwhale authorization page
          window.location.href = data.url;
        } else {
          throw Error("No authorization URL received from server");
        }
      } else if (data?.error) {
        throw Error(data.error);
      } else {
        throw Error(`Server error: ${response.status} ${response.statusText}`);
      }
    } catch (error) {
      console.error("Funkwhale connection error:", error);
      toast.error(
        <ToastMsg
          title="Failed to connect to Funkwhale"
          message={error.toString()}
        />
      );
    }
  };

  const handleNavidromeConnect = async (
    evt: React.FormEvent<HTMLFormElement>
  ) => {
    evt.preventDefault();
    if (!userHasEmail) {
      showEmailRequiredError();
      return;
    }

    try {
      const formData = new FormData(evt.currentTarget);
      let hostUrl = formData.get("navidromeHostUrl") as string;
      const username = formData.get("navidromeUsername") as string;
      const password = formData.get("navidromePassword") as string;

      if (!hostUrl || !username || !password) {
        throw Error(
          "Navidrome server URL, username, and password are required"
        );
      }

      if (!hostUrl.startsWith("http://") && !hostUrl.startsWith("https://")) {
        throw Error("Navidrome server URL must start with http:// or https://");
      }

      // Normalize URL by removing trailing slash to prevent double slash issues
      if (hostUrl.endsWith("/")) {
        hostUrl = hostUrl.slice(0, -1);
      }

      // If already connected, disconnect first to avoid duplicates
      if (permissions.navidrome === "listen") {
        try {
          await fetch(`/settings/music-services/navidrome/disconnect/`, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              Authorization: `Token ${currentUser?.auth_token}`,
            },
          });
        } catch (disconnectError) {
          // eslint-disable-next-line no-console
          console.warn(
            "Failed to disconnect before reconnecting:",
            disconnectError
          );
        }
      }

      const response = await fetch(
        `/settings/music-services/navidrome/connect/`,
        {
          method: "POST",
          body: JSON.stringify({
            host_url: hostUrl,
            username,
            password,
          }),
          headers: {
            "Content-Type": "application/json",
            Authorization: `Token ${currentUser?.auth_token}`,
          },
        }
      );

      let data;
      const contentType = response.headers.get("content-type");
      if (contentType && contentType.includes("application/json")) {
        data = await response.json();
      } else {
        throw Error("Server returned non-JSON response");
      }

      if (response.ok) {
        if (navidromeAuth) {
          navidromeAuth.instance_url = hostUrl;
          navidromeAuth.username = username;
        }

        // Update edit values state
        setNavidromeEditValues({
          hostUrl,
          username,
        });

        // Exit edit mode if we were editing
        setNavidromeIsEditing(false);

        toast.success(
          <ToastMsg
            title="Success"
            message="Successfully connected to Navidrome!"
          />
        );
        setPermissions((prev) => ({ ...prev, navidrome: "listen" }));
      } else if (data?.error) {
        throw Error(data.error);
      } else {
        throw Error(`Server error: ${response.status} ${response.statusText}`);
      }
    } catch (error) {
      toast.error(
        <ToastMsg
          title="Failed to connect to Navidrome"
          message={error.toString()}
        />
      );
    }
  };

  const handleQobuzLogin = async (evt: React.FormEvent<HTMLFormElement>) => {
    evt.preventDefault();
    if (!userHasEmail) {
      showEmailRequiredError();
      return;
    }
    const form = evt.currentTarget;
    try {
      const formData = new FormData(form);
      const email = formData.get("qobuzEmail") as string;
      const password = formData.get("qobuzPassword") as string;
      if (!email || !password) {
        throw Error("Qobuz email and password are required");
      }
      const response = await fetch(`/settings/music-services/qobuz/connect/`, {
        method: "POST",
        body: JSON.stringify({ email, password }),
        headers: {
          "Content-Type": "application/json",
          Authorization: `Token ${currentUser?.auth_token}`,
        },
      });
      if (!response.ok) {
        let message = `Server error: ${response.status} ${response.statusText}`;
        try {
          const data = await response.json();
          message = data?.error ?? message;
        } catch {
          // keep the generic message
        }
        throw Error(message);
      }
      form.reset();
      if (qobuzAuth) qobuzAuth.connected = true;
      setPermissions((prev) => ({ ...prev, qobuz: "listen" }));
      toast.success(
        <ToastMsg title="Success" message="Successfully connected to Qobuz!" />
      );
    } catch (error) {
      toast.error(
        <ToastMsg
          title="Failed to connect to Qobuz"
          message={error.message ?? error.toString()}
        />
      );
    }
  };

  const handleNavidromeEditToggle = () => {
    if (navidromeIsEditing) {
      // If we're saving, submit the form
      const form = document.getElementById("navidrome-form") as HTMLFormElement;
      if (form) {
        form.requestSubmit();
      }
    } else {
      // Start editing
      setNavidromeIsEditing(true);
    }
  };

  const handleImportNavidromeStarred = React.useCallback(
    async (evt: React.MouseEvent<HTMLButtonElement>) => {
      evt.preventDefault();
      try {
        if (!currentUser?.auth_token || !navidromeAuth?.username) {
          throw Error("Navidrome username or ListenBrainz auth token missing");
        }
        const { importFeedback } = APIService;
        const response = await importFeedback(
          currentUser.auth_token,
          navidromeAuth.username,
          "navidrome" as any
        );
        const {
          total_imported: imported,
          total_found: total,
        } = response as any;
        toast.success(
          <ToastMsg
            title="Import Successful"
            message={
              <div>
                Succesfully imported {imported || 0} out of {total} starred
                tracks from Navidrome
                <br />
                <Link to="/my/taste">
                  Click here to see your newly loved tracks
                </Link>
              </div>
            }
          />
        );
      } catch (error) {
        toast.error(
          <ToastMsg
            title="Import Failed"
            message={error.message || error.toString()}
          />
        );
      }
    },
    [currentUser?.auth_token, navidromeAuth?.username, APIService]
  );

  React.useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const funkwhaleError = params.get("error");
    const funkwhaleSuccess = params.get("success");
    const navidromeError = params.get("navidrome_error");
    const navidromeSuccess = params.get("navidrome_success");
    const soundcloudError = params.get("soundcloud_error");
    const qobuzError = params.get("qobuz_error");
    const qobuzSuccess = params.get("qobuz_success");
    const serviceError = params.get("service_error");

    if (funkwhaleSuccess === "Successfully connected to Funkwhale") {
      toast.success(
        <ToastMsg
          title="Success"
          message="Successfully connected to Funkwhale!"
        />
      );
      setPermissions((prev) => ({ ...prev, funkwhale: "listen" }));
    } else if (funkwhaleError) {
      toast.error(
        <ToastMsg
          title="Funkwhale Connection Error"
          message={decodeURIComponent(funkwhaleError)}
        />
      );
    }

    if (navidromeSuccess === "Successfully connected to Navidrome") {
      toast.success(
        <ToastMsg
          title="Success"
          message="Successfully connected to Navidrome!"
        />
      );
      setPermissions((prev) => ({ ...prev, navidrome: "listen" }));
    } else if (navidromeError) {
      toast.error(
        <ToastMsg
          title="Navidrome Connection Error"
          message={decodeURIComponent(navidromeError)}
        />
      );
    }

    if (qobuzSuccess) {
      toast.success(
        <ToastMsg title="Success" message="Successfully connected to Qobuz!" />
      );
      if (qobuzAuth) qobuzAuth.connected = true;
      setPermissions((prev) => ({ ...prev, qobuz: "listen" }));
    } else if (qobuzError) {
      toast.error(
        <ToastMsg
          title="Qobuz Connection Error"
          message={decodeURIComponent(qobuzError)}
        />
      );
    }

    if (soundcloudError) {
      toast.error(
        <ToastMsg
          title="SoundCloud Connection Error"
          message={decodeURIComponent(soundcloudError)}
        />
      );
    }

    if (serviceError) {
      toast.error(
        <ToastMsg
          title="Connection Error"
          message={decodeURIComponent(serviceError)}
        />
      );
    }

    // Clear the query parameters from the URL for both success and error cases
    if (
      funkwhaleSuccess ||
      funkwhaleError ||
      navidromeSuccess ||
      navidromeError ||
      soundcloudError ||
      qobuzSuccess ||
      qobuzError ||
      serviceError
    ) {
      window.history.replaceState(
        {},
        document.title,
        window.location.pathname + window.location.hash
      );
    }
  }, [funkwhaleAuth?.instance_url, navidromeAuth?.instance_url, qobuzAuth]);

  return (
    <>
      <Helmet>
        <title>External Music Services</title>
      </Helmet>
      <div id="user-profile">
        <h2 className="page-title">Connect third-party music services</h2>
      </div>
      <p>
        To play music on ListenBrainz, your browser must allow media autoplay
        for this site.
        <br />
        If you encounter issues with any service, try disconnecting and
        reconnecting it.
      </p>
      <br />

      {!userHasEmail && (
        <EmailVerificationRequiredAlert action="connecting music services" />
      )}

      <Accordion className="services-grid">
        <MusicServiceCard
          serviceId="spotify"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.spotify.icon}
              className="service-icon"
              color={dataSourcesInfo.spotify.color}
            />
          }
          title="Spotify"
          isConnected={isConnected("spotify")}
        >
          <p>
            Connect to your Spotify account to read your listening history, play
            music on ListenBrainz (requires Spotify Premium), or both.
          </p>
          <div
            className="alert alert-secondary alert-dismissible fade show"
            role="alert"
          >
            Spotify will ask for permission to read your email address, your
            private information and your birthdate, to determine if you are a
            premium user.
            <br />
            <b>ListenBrainz will never read these pieces of data</b>. You can{" "}
            <a
              href="https://github.com/metabrainz/listenbrainz-server/blob/master/listenbrainz/listens_importer/spotify.py"
              target="_blank"
              rel="noreferrer"
            >
              inspect our source code
            </a>{" "}
            at any time!
            <button
              type="button"
              className="btn-close"
              data-bs-dismiss="alert"
              aria-label="Close"
            />
          </div>

          <div className="music-service-selection">
            <form onSubmit={(e) => e.preventDefault}>
              <ServicePermissionButton
                service="spotify"
                current={permissions.spotify}
                value="both"
                title="Activate both features (recommended)"
                details="Permanently record your listening history and make it available for others to view and explore. Discover and play songs on ListenBrainz, and import/export playlists to and from Spotify."
                handlePermissionChange={handlePermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="spotify"
                current={permissions.spotify}
                value="listen"
                title="Play music on ListenBrainz"
                details="Discover and play songs on ListenBrainz, and import/export playlists to and from Spotify."
                handlePermissionChange={handlePermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="spotify"
                current={permissions.spotify}
                value="import"
                title="Record listening history"
                details="Record your listening history permanently and make it available for others to view and explore."
                handlePermissionChange={handlePermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="spotify"
                current={permissions.spotify}
                value="disable"
                title="Disable"
                details="You won't be able to listen to music on ListenBrainz or import listens using Spotify."
                handlePermissionChange={handlePermissionChange}
              />
            </form>
          </div>
        </MusicServiceCard>

        <MusicServiceCard
          serviceId="critiquebrainz"
          icon={
            <img
              src="/static/img/meb-icons/CritiqueBrainz.svg"
              alt="CritiqueBrainz logo"
              className="service-icon"
              width="32"
              height="32"
            />
          }
          title="CritiqueBrainz"
          isConnected={isConnected("critiquebrainz")}
        >
          <p>
            Connect to your CritiqueBrainz account to publish reviews directly
            from ListenBrainz. Reviews are public on ListenBrainz and
            CritiqueBrainz.
            <br />
            To view or delete your reviews, visit your{" "}
            <a href="https://critiquebrainz.org/">CritiqueBrainz profile.</a>
          </p>
          <br />
          <div className="music-service-selection">
            <form>
              <ServicePermissionButton
                service="critiquebrainz"
                current={permissions.critiquebrainz}
                value="review"
                title="Publish reviews for your listens"
                details="Publish reviews from ListenBrainz."
                handlePermissionChange={handlePermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="critiquebrainz"
                current={permissions.critiquebrainz}
                value="disable"
                title="Disable"
                details="You will not be able to publish reviews from ListenBrainz."
                handlePermissionChange={handlePermissionChange}
              />
            </form>
          </div>
        </MusicServiceCard>

        <LFMMusicServicePermissions
          serviceName="lastfm"
          serviceDisplayName="Last.FM"
          existingPermissions={permissions.lastfm}
          externalUserId={loaderData.current_lastfm_settings?.external_user_id}
          existingLatestListenedAt={
            loaderData.current_lastfm_settings?.latest_listened_at
          }
          userHasEmail={userHasEmail}
          canImportFeedback
        />

        <LFMMusicServicePermissions
          serviceName="librefm"
          serviceDisplayName="Libre.FM"
          existingPermissions={permissions.librefm}
          externalUserId={loaderData.current_librefm_settings?.external_user_id}
          existingLatestListenedAt={
            loaderData.current_librefm_settings?.latest_listened_at
          }
          userHasEmail={userHasEmail}
          canImportFeedback
        />

        <MusicServiceCard
          serviceId="soundcloud"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.soundcloud.icon}
              className="service-icon"
              color={dataSourcesInfo.soundcloud.color}
            />
          }
          title="SoundCloud"
          isConnected={isConnected("soundcloud")}
        >
          <p>
            Connect to your SoundCloud account to play music on ListenBrainz.
          </p>
          <br />
          <div className="music-service-selection">
            <form>
              <ServicePermissionButton
                service="soundcloud"
                current={permissions.soundcloud}
                value="listen"
                title="Play music on ListenBrainz"
                details="Connect to your SoundCloud account to play music using SoundCloud on ListenBrainz."
                handlePermissionChange={handlePermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="soundcloud"
                current={permissions.soundcloud}
                value="disable"
                title="Disable"
                details="You will not be able to listen to music on ListenBrainz using SoundCloud."
                handlePermissionChange={handlePermissionChange}
              />
            </form>
          </div>
        </MusicServiceCard>

        <MusicServiceCard
          serviceId="appleMusic"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.appleMusic.icon}
              className="service-icon"
              color={dataSourcesInfo.appleMusic.color}
            />
          }
          title="Apple Music"
          isConnected={isConnected("appleMusic")}
        >
          <p>
            Connect to your Apple Music account to play music on ListenBrainz.
            <br />
            Full length track playback requires a Apple Music subscription.
            <br />
          </p>
          <div
            className="alert alert-info alert-dismissible fade show"
            role="alert"
          >
            Apple Music requires you to repeat the sign-in process every 6
            months.
            <button
              type="button"
              className="btn-close"
              data-bs-dismiss="alert"
              aria-label="Close"
            />
          </div>
          <div className="music-service-selection">
            <form>
              <ServicePermissionButton
                service="appleMusic"
                current={permissions.appleMusic}
                value="listen"
                title="Play music on ListenBrainz"
                details="Play music using Apple Music on ListenBrainz."
                handlePermissionChange={handleAppleMusicPermissionChange}
                disabled={!userHasEmail}
              />
              <ServicePermissionButton
                service="appleMusic"
                current={permissions.appleMusic}
                value="disable"
                title="Disable"
                details="You won't be able to listen to music on ListenBrainz using Apple Music."
                handlePermissionChange={handleAppleMusicPermissionChange}
              />
            </form>
          </div>
        </MusicServiceCard>

        <MusicServiceCard
          serviceId="funkwhale"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.funkwhale.icon}
              color={dataSourcesInfo.funkwhale.color}
              className="service-icon"
            />
          }
          title="Funkwhale"
          isConnected={isConnected("funkwhale")}
        >
          <p>Connect to your Funkwhale server to play music on ListenBrainz.</p>
          {permissions.funkwhale !== "listen" && (
            <div
              className="alert alert-warning alert-dismissible fade show"
              role="alert"
            >
              <strong>Important:</strong> You must be already logged into your
              Funkwhale server before connecting it to ListenBrainz.
              <button
                type="button"
                className="btn-close"
                data-bs-dismiss="alert"
                aria-label="Close"
              />
            </div>
          )}
          <form onSubmit={handleFunkwhaleConnect}>
            <div className="flex flex-wrap" style={{ gap: "1em" }}>
              <div>
                <label className="form-label" htmlFor="funkwhaleHostUrl">
                  Your Funkwhale server URL:
                </label>
                <input
                  type="url"
                  className="form-control"
                  id="funkwhaleHostUrl"
                  name="funkwhaleHostUrl"
                  placeholder={
                    permissions.funkwhale === "listen"
                      ? funkwhaleAuth?.instance_url ||
                        "Connected Funkwhale server"
                      : "https://funkwhale.funkwhale.test/"
                  }
                  defaultValue={funkwhaleAuth?.instance_url || ""}
                  readOnly={permissions.funkwhale === "listen"}
                  disabled={!userHasEmail}
                />
              </div>
            </div>
            <br />
            <div className="music-service-selection">
              <button
                type="submit"
                className="music-service-option"
                style={{ width: "100%" }}
                disabled={!userHasEmail || permissions.funkwhale === "listen"}
              >
                <input
                  readOnly
                  type="radio"
                  id="funkwhale_listen"
                  name="funkwhale"
                  value="listen"
                  checked={permissions.funkwhale === "listen"}
                />
                <label htmlFor="funkwhale_listen">
                  <div className="title">
                    {permissions.funkwhale === "listen"
                      ? "Connected to"
                      : "Connect to"}{" "}
                    Funkwhale
                  </div>
                  <div className="details">
                    Connect to your Funkwhale server to play music on
                    ListenBrainz.
                  </div>
                </label>
              </button>
              <ServicePermissionButton
                service="funkwhale"
                current={permissions.funkwhale}
                value="disable"
                title="Disable"
                details="You will not be able to listen to music on ListenBrainz using Funkwhale."
                handlePermissionChange={handlePermissionChange}
              />
            </div>
          </form>
        </MusicServiceCard>

        <MusicServiceCard
          serviceId="navidrome"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.navidrome.icon}
              color={dataSourcesInfo.navidrome.color}
              className="service-icon"
            />
          }
          title="Navidrome"
          isConnected={isConnected("navidrome")}
        >
          <p>Connect to your Navidrome server to play music on ListenBrainz.</p>
          {permissions.navidrome !== "listen" && (
            <div
              className="alert alert-warning alert-dismissible fade show"
              role="alert"
            >
              <strong>Important:</strong> Make sure your Navidrome server is
              accessible and you have the correct credentials.
              <button
                type="button"
                className="btn-close"
                data-bs-dismiss="alert"
                aria-label="Close"
              />
            </div>
          )}
          <form id="navidrome-form" onSubmit={handleNavidromeConnect}>
            <div className="flex flex-wrap" style={{ gap: "1em" }}>
              <div>
                <label className="form-label" htmlFor="navidromeHostUrl">
                  Your Navidrome server URL:
                </label>
                <input
                  type="url"
                  className="form-control"
                  id="navidromeHostUrl"
                  name="navidromeHostUrl"
                  placeholder={
                    permissions.navidrome === "listen"
                      ? navidromeAuth?.instance_url ||
                        "Connected Navidrome server"
                      : "https://navidrome.example.com/"
                  }
                  value={navidromeEditValues.hostUrl}
                  onChange={(e) =>
                    setNavidromeEditValues((prev) => ({
                      ...prev,
                      hostUrl: e.target.value,
                    }))
                  }
                  readOnly={
                    !navidromeIsEditing && permissions.navidrome === "listen"
                  }
                  disabled={!userHasEmail}
                  required={
                    navidromeIsEditing || permissions.navidrome !== "listen"
                  }
                />
              </div>
              <div>
                <label className="form-label" htmlFor="navidromeUsername">
                  Username:
                </label>
                <input
                  type="text"
                  className="form-control"
                  id="navidromeUsername"
                  name="navidromeUsername"
                  placeholder={
                    permissions.navidrome === "listen"
                      ? navidromeAuth?.username || "Connected user"
                      : "Navidrome username"
                  }
                  value={navidromeEditValues.username}
                  onChange={(e) =>
                    setNavidromeEditValues((prev) => ({
                      ...prev,
                      username: e.target.value,
                    }))
                  }
                  readOnly={
                    !navidromeIsEditing && permissions.navidrome === "listen"
                  }
                  disabled={!userHasEmail}
                  required={
                    navidromeIsEditing || permissions.navidrome !== "listen"
                  }
                />
              </div>
              {(navidromeIsEditing || permissions.navidrome !== "listen") && (
                <div>
                  <label className="form-label" htmlFor="navidromePassword">
                    Password:
                  </label>
                  <input
                    type="password"
                    className="form-control"
                    id="navidromePassword"
                    name="navidromePassword"
                    placeholder="Navidrome password"
                    required
                  />
                </div>
              )}
              <div style={{ flex: 0, alignSelf: "end" }}>
                <button
                  disabled={!userHasEmail || permissions.navidrome !== "listen"}
                  type="button"
                  className={`btn ${navidromeEditButtonClass}`}
                  onClick={handleNavidromeEditToggle}
                >
                  {navidromeIsEditing ? "Save" : "Edit"}
                </button>
              </div>
            </div>
            <br />
            <div className="music-service-selection">
              <button
                type="submit"
                className="music-service-option"
                style={{ width: "100%" }}
                disabled={!userHasEmail || permissions.navidrome === "listen"}
              >
                <input
                  readOnly
                  type="radio"
                  id="navidrome_listen"
                  name="navidrome"
                  value="listen"
                  checked={permissions.navidrome === "listen"}
                />
                <label htmlFor="navidrome_listen">
                  <div className="title">
                    {permissions.navidrome === "listen"
                      ? "Connected to"
                      : "Connect to"}{" "}
                    Navidrome
                  </div>
                  <div className="details">
                    Connect to your Navidrome server to play music on
                    ListenBrainz.
                  </div>
                </label>
              </button>
              <button
                type="button"
                className="music-service-option"
                onClick={handleImportNavidromeStarred}
                disabled={permissions.navidrome !== "listen"}
              >
                <input
                  readOnly
                  type="radio"
                  id="navidrome_import_starred_tracks"
                  name="navidrome"
                  value="starred_tracks"
                  checked={false}
                  disabled={permissions.navidrome !== "listen"}
                />
                <label htmlFor="navidrome_import_starred_tracks">
                  <div className="title">Import starred tracks</div>
                  <div className="details">
                    Can only be run manually to import your starred tracks from
                    Navidrome.{" "}
                    <b>
                      Your Navidrome server must be accessible over the public
                      internet.
                    </b>{" "}
                    You can run it again without creating duplicates.
                  </div>
                </label>
              </button>
              <ServicePermissionButton
                service="navidrome"
                current={permissions.navidrome}
                value="disable"
                title="Disable"
                details="You will not be able to listen to music on ListenBrainz using Navidrome."
                handlePermissionChange={handlePermissionChange}
              />
            </div>
          </form>
        </MusicServiceCard>

        {loaderData.qobuz_available && (
          <MusicServiceCard
            serviceId="qobuz"
            icon={
              <FontAwesomeIcon
                icon={dataSourcesInfo.qobuz.icon}
                color={dataSourcesInfo.qobuz.color}
                className="service-icon"
              />
            }
            title="Qobuz"
            isConnected={isConnected("qobuz")}
          >
            <p>
              Connect your Qobuz account to play music on ListenBrainz. A Qobuz
              subscription that allows streaming is required.
            </p>
            {!loaderData.qobuz_oauth_available &&
              permissions.qobuz !== "listen" && (
                <form id="qobuz-form" onSubmit={handleQobuzLogin}>
                  <div className="flex flex-wrap" style={{ gap: "1em" }}>
                    <div>
                      <label className="form-label" htmlFor="qobuzEmail">
                        Qobuz email:
                      </label>
                      <input
                        type="email"
                        className="form-control"
                        id="qobuzEmail"
                        name="qobuzEmail"
                        autoComplete="username"
                        disabled={!userHasEmail}
                        required
                      />
                    </div>
                    <div>
                      <label className="form-label" htmlFor="qobuzPassword">
                        Password:
                      </label>
                      <input
                        type="password"
                        className="form-control"
                        id="qobuzPassword"
                        name="qobuzPassword"
                        autoComplete="current-password"
                        disabled={!userHasEmail}
                        required
                      />
                    </div>
                  </div>
                  <small className="form-text">
                    Your password is only sent to Qobuz to sign in and is not
                    stored by ListenBrainz.
                  </small>
                  <br />
                  <br />
                  <button
                    type="submit"
                    className="btn btn-primary"
                    disabled={!userHasEmail}
                  >
                    Connect to Qobuz
                  </button>
                </form>
              )}
            <div className="music-service-selection">
              {loaderData.qobuz_oauth_available && (
                <ServicePermissionButton
                  service="qobuz"
                  current={permissions.qobuz}
                  value="listen"
                  title="Play music on ListenBrainz"
                  details="Sign in with Qobuz to play music from your Qobuz subscription on ListenBrainz."
                  handlePermissionChange={handlePermissionChange}
                />
              )}
              <ServicePermissionButton
                service="qobuz"
                current={permissions.qobuz}
                value="disable"
                title="Disable"
                details="You will not be able to listen to music on ListenBrainz using Qobuz."
                handlePermissionChange={handlePermissionChange}
              />
            </div>
          </MusicServiceCard>
        )}

        <MusicServiceCard
          serviceId="youtube"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.youtube.icon}
              className="service-icon"
              color={dataSourcesInfo.youtube.color}
            />
          }
          title="YouTube"
          isConnected
          collapsible={false}
          statusLabel="Active"
        >
          <p>
            Playing music using YouTube on ListenBrainz does not require an
            account to be connected.
          </p>
        </MusicServiceCard>

        <MusicServiceCard
          serviceId="internetarchive"
          icon={
            <FontAwesomeIcon
              icon={dataSourcesInfo.internetArchive.icon}
              className="service-icon"
              color={dataSourcesInfo.internetArchive.color}
            />
          }
          title="Internet Archive"
          isConnected
          collapsible={false}
          statusLabel="Active"
        >
          <p>
            Playing music using InternetArchive on ListenBrainz does not require
            an account to be connected.
          </p>
        </MusicServiceCard>
      </Accordion>
    </>
  );
}
