import * as React from "react";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faQuestionCircle } from "@fortawesome/free-solid-svg-icons";
import { faBandcamp } from "@fortawesome/free-brands-svg-icons";
import Tooltip from "../../../../components/Tooltip";
import ServicePermissionButton from "./ExternalServiceButton";
import GlobalAppContext from "../../../../utils/GlobalAppContext";
import MusicServiceCard from "./MusicServiceCard";

export default function BandcampConnection({
  connected,
  userHasEmail,
}: {
  connected: boolean;
  userHasEmail: boolean;
}) {
  const { bandcampAuth, currentUser } = React.useContext(GlobalAppContext);
  const formRef = React.useRef<HTMLFormElement>(null);
  const [editing, setEditing] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState("");

  const updateConnection = async (
    action: "connect" | "disconnect",
    credentials?: { username: string; password: string }
  ) => {
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        `/settings/music-services/bandcamp/${action}/`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Token ${currentUser.auth_token}`,
          },
          body: JSON.stringify(credentials ?? {}),
        }
      );
      if (!response.ok) {
        const result = await response.json();
        throw new Error(
          result.error ?? "Could not update your Bandcamp connection."
        );
      }
      // Reload global auth props and the mounted player after connecting,
      // replacing credentials, or disconnecting during playback.
      window.location.reload();
    } catch (err) {
      setError(err.message || "Could not update your Bandcamp connection.");
      setBusy(false);
    }
  };

  const connect = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!userHasEmail || busy || (connected && !editing)) return;
    const form = event.currentTarget;
    const usernameInput = form.elements.namedItem(
      "username"
    ) as HTMLInputElement;
    const passwordInput = form.elements.namedItem(
      "password"
    ) as HTMLInputElement;
    const credentials = {
      username: usernameInput.value.trim(),
      password: passwordInput.value,
    };
    // Do not retain the password in component state or after submission.
    passwordInput.value = "";
    updateConnection("connect", credentials);
  };

  return (
    <MusicServiceCard
      serviceId="bandcamp"
      title="Bandcamp"
      icon={
        <FontAwesomeIcon
          icon={faBandcamp}
          color="#1da0c3"
          className="service-icon"
        />
      }
      isConnected={connected}
    >
      <p>Play music from your Bandcamp collection on ListenBrainz.</p>
      <p>
        Generate Subsonic credentials in your{" "}
        <a
          href="https://bandcamp.com/settings?pane=fan"
          target="_blank"
          rel="noopener noreferrer"
        >
          Bandcamp settings
        </a>
        . Use those credentials here, rather than your regular Bandcamp
        password.
      </p>
      {error && (
        <div className="alert alert-danger" role="alert">
          {error}
        </div>
      )}
      <form ref={formRef} onSubmit={connect}>
        <div className="flex flex-wrap" style={{ gap: "1em" }}>
          <div>
            <label className="form-label" htmlFor="bandcamp-username">
              Subsonic username
            </label>
            <input
              id="bandcamp-username"
              type="text"
              className="form-control"
              name="username"
              placeholder="Bandcamp Subsonic username"
              defaultValue={bandcampAuth?.username ?? ""}
              autoComplete="off"
              readOnly={connected && !editing}
              required
              disabled={busy || !userHasEmail}
            />
          </div>
          {(!connected || editing) && (
            <div>
              <label className="form-label" htmlFor="bandcamp-password">
                Subsonic password
              </label>
              <input
                id="bandcamp-password"
                className="form-control"
                name="password"
                type="password"
                placeholder="Bandcamp Subsonic password"
                autoComplete="new-password"
                required
                disabled={busy || !userHasEmail}
              />
            </div>
          )}
          <div style={{ flex: 0, alignSelf: "end" }}>
            {editing ? (
              <button
                type="submit"
                className="btn btn-success"
                disabled={busy || !userHasEmail}
              >
                Save
              </button>
            ) : (
              <button
                type="button"
                className={`btn ${connected ? "btn-warning" : "btn-default"}`}
                disabled={busy || !userHasEmail || !connected}
                onClick={() => setEditing(true)}
              >
                Edit
              </button>
            )}
          </div>
          {editing && (
            <div style={{ flex: 0, alignSelf: "end" }}>
              <button
                type="button"
                className="btn btn-link"
                disabled={busy}
                onClick={() => {
                  formRef.current?.reset();
                  setEditing(false);
                }}
              >
                Cancel
              </button>
            </div>
          )}
        </div>
        <br />
        <div className="music-service-selection">
          <ServicePermissionButton
            service="bandcamp"
            current={connected ? "listen" : "disable"}
            value="listen"
            title={connected ? "Connected to Bandcamp" : "Connect to Bandcamp"}
            details="Play music from your Bandcamp collection on ListenBrainz."
            disabled={busy || !userHasEmail}
            handlePermissionChange={() => formRef.current?.requestSubmit()}
          />
          <ServicePermissionButton
            service="bandcamp"
            current={connected ? "listen" : "disable"}
            value="disable"
            title="Disable"
            details="You won't be able to listen to music on ListenBrainz using Bandcamp."
            disabled={busy}
            handlePermissionChange={() => updateConnection("disconnect")}
          />
        </div>
      </form>
    </MusicServiceCard>
  );
}
