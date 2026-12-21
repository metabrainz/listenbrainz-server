/* eslint-disable no-console */
import * as React from "react";
import { toast } from "react-toastify";
import { io } from "socket.io-client";
import { useLoaderData } from "react-router";
import GlobalAppContext from "../utils/GlobalAppContext";
import buildAuthUrl from "../utils/auth";

import MetadataViewer from "./components/MetadataViewer";
import { ToastMsg } from "../notifications/Notifications";

export type PlayingNowPageProps = {
  playingNow?: Listen;
};

export default function PlayingNowPage(props: PlayingNowPageProps) {
  const { playingNow } = props;
  const { APIService, currentUser } = React.useContext(GlobalAppContext);
  const username = currentUser?.name;
  const token = currentUser?.auth_token;
  const [currentListen, setCurrentListen] = React.useState(playingNow);
  const [recordingData, setRecordingData] = React.useState<MetadataLookup>();

  React.useEffect(() => {
    if (!username) {
      return undefined;
    }

    // A live event supersedes both the initial fetch and any older lookup.
    let latestRequest = 0;
    const onNewPlayingNow = async (listen: Listen) => {
      latestRequest += 1;
      const request = latestRequest;
      setCurrentListen(listen);
      setRecordingData(undefined);
      try {
        const metadata = await APIService.lookupRecordingMetadata(
          token || "",
          listen.track_metadata.track_name,
          listen.track_metadata.artist_name
        );
        if (request === latestRequest && metadata) {
          setRecordingData(metadata);
        }
      } catch (error) {
        if (request !== latestRequest) return;
        toast.error(
          <ToastMsg
            title="Could not load currently playing track"
            message={error.message}
          />,
          { toastId: "load-playback-error" }
        );
      }
    };

    const socket = io(`${window.location.origin}`, { path: "/socket.io/" });
    socket.on("connect", () => {
      socket.emit("json", { user: username });
    });
    socket.on("playing_now", async (data: string) => {
      try {
        const newPlayingNow = JSON.parse(data) as Listen;
        newPlayingNow.playing_now = true;
        await onNewPlayingNow(newPlayingNow);
      } catch (error) {
        toast.error(<ToastMsg title="Something went wrong" message={error} />, {
          toastId: "error",
        });
      }
    });

    if (playingNow) {
      onNewPlayingNow(playingNow);
    } else {
      APIService.getPlayingNowForUser(username)
        .then((listen) => {
          if (listen && latestRequest === 0) {
            onNewPlayingNow(listen);
          }
        })
        .catch((error) => {
          if (latestRequest !== 0) return;
          toast.error(
            <ToastMsg
              title="Error fetching your currently playing track"
              message={error.message ?? error}
            />,
            { toastId: "playing-now-error" }
          );
        });
    }

    return () => {
      latestRequest += 1;
      socket.close();
    };
  }, [APIService, username, token, playingNow]);

  if (!currentUser) {
    return (
      <div>
        Please <a href={buildAuthUrl("login")}>log in to ListenBrainz</a>
      </div>
    );
  }

  return (
    <MetadataViewer recordingData={recordingData} playingNow={currentListen} />
  );
}

export function PlayingNowPageWrapper() {
  const { playingNow } = useLoaderData() as PlayingNowPageProps;
  return <PlayingNowPage playingNow={playingNow} />;
}
