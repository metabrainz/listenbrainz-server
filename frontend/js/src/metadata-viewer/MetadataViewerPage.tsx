/* eslint-disable no-console */
import * as React from "react";
import { isEqual } from "lodash";
import { toast } from "react-toastify";
import { io } from "socket.io-client";
import { useLoaderData } from "react-router";
import GlobalAppContext from "../utils/GlobalAppContext";
import buildAuthUrl from "../utils/auth";

import MetadataViewer from "./components/MetadataViewer";
import { ToastMsg } from "../notifications/Notifications";

export type PlayingNowPageProps = {
  playingNow?: Listen;
  requestedAt?: number;
};

function UserPlayingNow({ playingNow, requestedAt }: PlayingNowPageProps) {
  const { APIService, currentUser } = React.useContext(GlobalAppContext);
  const { name: username, auth_token: token } = currentUser;
  const lastLiveUpdate = React.useRef(0);
  const failedLookup = React.useRef<Listen>();
  const [currentListen, setCurrentListen] = React.useState(playingNow);
  const [recording, setRecording] = React.useState<{
    listen: Listen;
    data: MetadataLookup;
  }>();

  // Only a refresh started after the last live update can supersede it.
  React.useLayoutEffect(() => {
    if (requestedAt !== undefined && requestedAt > lastLiveUpdate.current) {
      const failedListen = failedLookup.current;
      setCurrentListen((current) => {
        if (!isEqual(current, playingNow)) return playingNow;
        // Restart the lookup only if it failed for this listen.
        return current && current === failedListen ? { ...current } : current;
      });
    }
  }, [playingNow, requestedAt]);

  React.useEffect(() => {
    if (!username) return undefined;

    const socket = io(`${window.location.origin}`, { path: "/socket.io/" });
    socket.on("connect", () => {
      socket.emit("json", { user: username });
    });
    socket.on("playing_now", (data: string) => {
      try {
        const listen = JSON.parse(data) as Listen;
        listen.playing_now = true;
        lastLiveUpdate.current = performance.now();
        setCurrentListen(listen);
      } catch (error) {
        toast.error(<ToastMsg title="Something went wrong" message={error} />, {
          toastId: "error",
        });
      }
    });

    return () => {
      socket.close();
    };
  }, [username]);

  React.useEffect(() => {
    if (!username || currentListen || playingNow) return undefined;

    let cancelled = false;
    APIService.getPlayingNowForUser(username)
      .then((listen) => {
        if (!cancelled && listen) {
          setCurrentListen((current) => current ?? listen);
        }
      })
      .catch((error) => {
        if (cancelled) return;
        toast.error(
          <ToastMsg
            title="Error fetching your currently playing track"
            message={error.message ?? error}
          />,
          { toastId: "playing-now-error" }
        );
      });
    return () => {
      cancelled = true;
    };
  }, [APIService, username, currentListen, playingNow, requestedAt]);

  React.useEffect(() => {
    if (!currentListen?.track_metadata || !username) return undefined;

    failedLookup.current = undefined;
    let cancelled = false;
    APIService.lookupRecordingMetadata(
      token || "",
      currentListen.track_metadata.track_name,
      currentListen.track_metadata.artist_name
    )
      .then((metadata) => {
        if (!cancelled && metadata) {
          setRecording({ listen: currentListen, data: metadata });
        }
      })
      .catch((error) => {
        if (cancelled) return;
        failedLookup.current = currentListen;
        toast.error(
          <ToastMsg
            title="Could not load currently playing track"
            message={error.message}
          />,
          { toastId: "load-playback-error" }
        );
      });
    return () => {
      cancelled = true;
    };
  }, [APIService, username, token, currentListen]);

  // Never render the previous recording while the new lookup is pending.
  return (
    <MetadataViewer
      recordingData={
        recording?.listen === currentListen ? recording?.data : undefined
      }
      playingNow={currentListen}
    />
  );
}

export default function PlayingNowPage(props: PlayingNowPageProps) {
  const { currentUser } = React.useContext(GlobalAppContext);
  if (!currentUser) {
    return (
      <div>
        Please <a href={buildAuthUrl("login")}>log in to ListenBrainz</a>
      </div>
    );
  }

  return <UserPlayingNow key={currentUser.name} {...props} />;
}

export function PlayingNowPageWrapper() {
  const { playingNow, requestedAt } = useLoaderData() as PlayingNowPageProps;
  return (
    <PlayingNowPage
      playingNow={playingNow ?? undefined}
      requestedAt={requestedAt}
    />
  );
}
