import { chunk, findIndex, uniqBy } from "lodash";
import * as React from "react";

import {
  faCog,
  faPlayCircle,
  faPlusCircle,
  faRss,
} from "@fortawesome/free-solid-svg-icons";

import { sanitizeUrl } from "@braintree/sanitize-url";
import { IconProp } from "@fortawesome/fontawesome-svg-core";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import DOMPurify from "dompurify";
import { ReactSortable } from "react-sortablejs";
import { toast } from "react-toastify";
import { io, Socket } from "socket.io-client";
import { Helmet } from "react-helmet";
import { Link, useLoaderData, useNavigate, useRevalidator } from "react-router";
import { formatDuration, intervalToDuration } from "date-fns";
import NiceModal from "@ebay/nice-modal-react";
import { useSetAtom } from "jotai";
import { Dropdown } from "react-bootstrap";
import Card from "../components/Card";
import { ToastMsg } from "../notifications/Notifications";
import GlobalAppContext from "../utils/GlobalAppContext";
import SearchTrackOrMBID from "../utils/SearchTrackOrMBID";
import PlaylistItemCard from "./components/PlaylistItemCard";
import PlaylistMenu from "./components/PlaylistMenu";
import {
  getPlaylistExtension,
  getPlaylistId,
  getPlaylistTags,
  getRecordingMBIDFromJSPFTrack,
  isPlaylistOwner,
  LISTENBRAINZ_URI_PREFIX,
  PLAYLIST_TRACK_URI_PREFIX,
  PLAYLIST_URI_PREFIX,
  getTrackExtension,
} from "./utils";
import SyndicationFeedModal from "../components/SyndicationFeedModal";
import { getBaseUrl } from "../utils/utils";
import DuplicateTrackModal from "./components/DuplicateTrackModal";
import MoveTrackModal from "./components/MoveTrackModal";
import {
  addListenToBottomOfAmbientQueueAtom,
  moveAmbientQueueItemAtom,
  removeTrackFromAmbientQueueAtom,
  setAmbientQueueAtom,
} from "../common/brainzplayer/BrainzPlayerAtoms";
import AddAlbumModal, { AddAlbumModalResult } from "./components/AddAlbumModal";

export type PlaylistPageProps = {
  playlist: JSPFObject & {
    cover_art: CoverArtGridOptions;
  };
  coverArtGridOptions: CoverArtGridOptions[];
  coverArt: string;
};

export interface PlaylistPageState {
  playlist: JSPFPlaylist;
  loading: boolean;
}

// The server rejects requests with more recordings than this
// (MAX_RECORDINGS_PER_ADD in playlist_api.py)
const MAX_TRACKS_PER_ADD = 100;

type TrackSortKey =
  | "default"
  | "recently_added"
  | "title"
  | "artist"
  | "shuffle";

function shuffleTracks(tracks: JSPFTrack[]): JSPFTrack[] {
  const arr = [...tracks];
  for (let i = arr.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [arr[i], arr[j]] = [arr[j], arr[i]];
  }
  return arr;
}

function getTrackId(track: JSPFTrack): string {
  return track.id ?? getRecordingMBIDFromJSPFTrack(track);
}

// After add/remove: keep shuffle order, drop missing tracks, append new ones.
// A recording can appear several times, so entries are matched one occurrence at a time.
export function syncShuffledTracksWithPlaylist(
  shuffledOrder: JSPFTrack[],
  playlistTracks: JSPFTrack[]
): JSPFTrack[] {
  const unmatchedById = new Map<string, JSPFTrack[]>();
  playlistTracks.forEach((track) => {
    const id = getTrackId(track);
    unmatchedById.set(id, [...(unmatchedById.get(id) ?? []), track]);
  });

  const keptInShuffleOrder = shuffledOrder.flatMap((track) => {
    const match = unmatchedById.get(getTrackId(track))?.shift();
    return match ? [match] : [];
  });

  const newlyAdded = new Set([...unmatchedById.values()].flat());
  return [
    ...keptInShuffleOrder,
    ...playlistTracks.filter((track) => newlyAdded.has(track)),
  ];
}

const makeJSPFTrack = (trackMetadata: TrackMetadata): JSPFTrack => {
  return {
    identifier: [
      `${PLAYLIST_TRACK_URI_PREFIX}${
        trackMetadata.recording_mbid ??
        trackMetadata.additional_info?.recording_mbid
      }`,
    ],
    title: trackMetadata.track_name,
    creator: trackMetadata.artist_name,
  };
};

export default function PlaylistPage() {
  // Context
  const { currentUser, APIService, websocketsUrl } = React.useContext(
    GlobalAppContext
  );

  // BrainzPlayer Atoms
  const setAmbientQueue = useSetAtom(setAmbientQueueAtom);
  const addListenToBottomOfAmbientQueue = useSetAtom(
    addListenToBottomOfAmbientQueueAtom
  );
  const removeTrackFromAmbientQueue = useSetAtom(
    removeTrackFromAmbientQueueAtom
  );
  const moveAmbientQueueItem = useSetAtom(moveAmbientQueueItemAtom);

  const revalidator = useRevalidator();
  const navigate = useNavigate();
  // Loader data
  const {
    playlist: playlistProps,
    coverArtGridOptions,
    coverArt,
  } = useLoaderData() as PlaylistPageProps;
  // React-SortableJS expects an 'id' attribute and we can't change it, so add it to each object
  playlistProps?.playlist?.track?.forEach(
    (jspfTrack: JSPFTrack, index: number) => {
      // eslint-disable-next-line no-param-reassign
      jspfTrack.id = getRecordingMBIDFromJSPFTrack(jspfTrack);
    }
  );

  const currentCoverArt = playlistProps?.cover_art;

  // Ref
  const socketRef = React.useRef<Socket | null>(null);
  const searchInputRef = React.useRef<SearchInputImperativeHandle>(null);

  // States
  const [playlist, setPlaylist] = React.useState<JSPFPlaylist>(
    playlistProps?.playlist || {}
  );
  const { track: tracks } = playlist;
  const [dontAskAgain, setDontAskAgain] = React.useState(false);
  const [sortKey, setSortKey] = React.useState<TrackSortKey>("default");
  const [shuffledTracks, setShuffledTracks] = React.useState<
    JSPFTrack[] | null
  >(null);

  React.useEffect(() => {
    setPlaylist(playlistProps?.playlist || {});
  }, [playlistProps?.playlist]);

  const getTieBreaker = React.useCallback((a: JSPFTrack, b: JSPFTrack) => {
    return getTrackId(a).localeCompare(getTrackId(b));
  }, []);

  const sortedTracks = React.useMemo(() => {
    const base = tracks ?? [];

    switch (sortKey) {
      case "title":
        return [...base].sort((a, b) => {
          const titleA = a.title ?? "";
          const titleB = b.title ?? "";
          const cmp = titleA.toLowerCase().localeCompare(titleB.toLowerCase());
          return cmp !== 0 ? cmp : getTieBreaker(a, b);
        });
      case "artist":
        return [...base].sort((a, b) => {
          const artistA = a.creator ?? "";
          const artistB = b.creator ?? "";
          const cmp = artistA
            .toLowerCase()
            .localeCompare(artistB.toLowerCase());
          return cmp !== 0 ? cmp : getTieBreaker(a, b);
        });
      case "recently_added":
        return [...base].sort((a, b) => {
          const aTs = Date.parse(getTrackExtension(a)?.added_at || "");
          const bTs = Date.parse(getTrackExtension(b)?.added_at || "");

          const aValid = !Number.isNaN(aTs);
          const bValid = !Number.isNaN(bTs);

          if (aValid && bValid) {
            return aTs !== bTs ? bTs - aTs : getTieBreaker(a, b);
          }

          if (aValid) return -1;
          if (bValid) return 1;

          return getTieBreaker(a, b);
        });
      case "shuffle":
      case "default":
      default:
        return base;
    }
  }, [sortKey, tracks]);

  const displayedTracks =
    sortKey === "shuffle" && shuffledTracks ? shuffledTracks : sortedTracks;

  const setTrackSortOption = React.useCallback(
    (option: TrackSortKey) => {
      setSortKey(option);

      if (option === "shuffle") {
        setShuffledTracks(shuffleTracks(tracks ?? []));
      } else {
        setShuffledTracks(null);
      }
    },
    [tracks]
  );

  React.useEffect(() => {
    if (sortKey !== "shuffle") {
      return;
    }

    setShuffledTracks((prev) =>
      prev === null ? null : syncShuffledTracksWithPlaylist(prev, tracks ?? [])
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tracks]);

  // Functions
  const alertMustBeLoggedIn = () => {
    toast.error(
      <ToastMsg
        title="Error"
        message="You must be logged in for this operation"
      />,
      { toastId: "auth-error" }
    );
  };

  const alertNotAuthorized = () => {
    toast.error(
      <ToastMsg
        title="Not allowed"
        message="You are not authorized to modify this playlist"
      />,
      { toastId: "auth-error" }
    );
  };

  const handleError = (error: any) => {
    toast.error(<ToastMsg title="Error" message={error.message} />, {
      toastId: "error",
    });
  };

  const handlePlaylistChange = React.useCallback((data: JSPFPlaylist): void => {
    const newPlaylist = data;
    // rerun fetching metadata for all tracks?
    // or find new tracks and fetch metadata for them, add them to local Map

    // React-SortableJS expects an 'id' attribute and we can't change it, so add it to each object
    newPlaylist?.track?.forEach((jspfTrack: JSPFTrack, index: number) => {
      // eslint-disable-next-line no-param-reassign
      jspfTrack.id = getRecordingMBIDFromJSPFTrack(jspfTrack);
    });
    setPlaylist(newPlaylist);
  }, []);

  // Socket
  React.useEffect(() => {
    const socket = io(websocketsUrl || window.location.origin, {
      path: "/socket.io/",
    });
    socketRef.current = socket;

    const connectHandler = () => {
      socket.emit("joined", {
        playlist_id: getPlaylistId(playlist),
      });
    };
    const playlistChangeHandler = (data: JSPFPlaylist) => {
      handlePlaylistChange(data);
    };

    socket.on("connect", connectHandler);
    socket.on("playlist_changed", playlistChangeHandler);

    return () => {
      socket.off("connect", connectHandler);
      socket.off("playlist_changed", playlistChangeHandler);
      socket.close();
    };
  }, [handlePlaylistChange, playlist, websocketsUrl]);

  const emitPlaylistChanged = (newPlaylist: JSPFPlaylist): void => {
    socketRef.current?.emit("change_playlist", newPlaylist);
  };

  const onDeletePlaylist = async (): Promise<void> => {
    // Wait 1.5 second before navigating to user playlists page
    await new Promise((resolve) => {
      setTimeout(resolve, 1500);
    });
    navigate(`/user/${encodeURIComponent(currentUser?.name)}/playlists`);
  };

  const onPlaylistSave = (newPlaylist: JSPFPlaylist) => {
    emitPlaylistChanged(newPlaylist);
    revalidator.revalidate();
  };

  const hasRightToEdit = (): boolean => {
    const collaborators = getPlaylistExtension(playlist)?.collaborators ?? [];
    if (isPlaylistOwner(playlist, currentUser)) {
      return true;
    }
    return (
      collaborators.findIndex(
        (collaborator) => collaborator === currentUser?.name
      ) >= 0
    );
  };

  const addTrack = async (
    selectedTrackMetadata: TrackMetadata
  ): Promise<void> => {
    if (!selectedTrackMetadata) {
      return;
    }
    if (!currentUser?.auth_token) {
      alertMustBeLoggedIn();
      return;
    }
    if (!hasRightToEdit()) {
      alertNotAuthorized();
      return;
    }
    try {
      const jspfTrack = makeJSPFTrack(selectedTrackMetadata);

      // check if the track is already in the playlist
      const trackMBID = getRecordingMBIDFromJSPFTrack(jspfTrack);
      const isDuplicate = playlist.track.some((track) => {
        const existingMBID = getRecordingMBIDFromJSPFTrack(track);
        return existingMBID === trackMBID;
      });
      if (isDuplicate && !dontAskAgain) {
        const [confirmed, dontAskAgainValue] = await NiceModal.show<
          [boolean, boolean],
          any
        >(DuplicateTrackModal, {
          message:
            "This track is already in the playlist. Do you want to add it anyway?",
          dontAskAgain,
        });
        setDontAskAgain(dontAskAgainValue);
        if (!confirmed) {
          return;
        }
      }

      await APIService.addPlaylistItems(
        currentUser.auth_token,
        getPlaylistId(playlist),
        [jspfTrack]
      );
      addListenToBottomOfAmbientQueue(jspfTrack);

      toast.success(
        <ToastMsg
          title="Added Track"
          message={`${selectedTrackMetadata.track_name} by ${selectedTrackMetadata.artist_name}`}
        />,
        { toastId: "added-track" }
      );
      jspfTrack.id = selectedTrackMetadata.recording_mbid;
      const newPlaylist = {
        ...playlist,
        track: [...playlist.track, jspfTrack],
      };
      emitPlaylistChanged(newPlaylist);
      revalidator.revalidate();
    } catch (error) {
      handleError(error);
    }
  };

  // Lets the user pick tracks from an album, then adds the ones not already there
  const addAlbum = async (urlOrMBID: string): Promise<void> => {
    searchInputRef.current?.reset();
    if (!currentUser?.auth_token) {
      alertMustBeLoggedIn();
      return;
    }
    if (!hasRightToEdit()) {
      alertNotAuthorized();
      return;
    }

    const result = await NiceModal.show<AddAlbumModalResult | undefined, any>(
      AddAlbumModal,
      { initialText: urlOrMBID }
    );
    if (!result) {
      return;
    }
    if ("recordingURL" in result) {
      searchInputRef.current?.triggerSearch(result.recordingURL);
      return;
    }

    const existingMBIDs = new Set(
      playlist.track.map(getRecordingMBIDFromJSPFTrack)
    );
    const newTracks = uniqBy(
      result.tracks.map((trackMetadata) => {
        const jspfTrack = makeJSPFTrack(trackMetadata);
        jspfTrack.id = getRecordingMBIDFromJSPFTrack(jspfTrack);
        return jspfTrack;
      }),
      "id"
    ).filter((track) => !existingMBIDs.has(track.id!));
    const skippedCount = result.tracks.length - newTracks.length;
    if (!newTracks.length) {
      toast.info(
        <ToastMsg
          title="Nothing to add"
          message="All the selected tracks are already in the playlist"
        />,
        { toastId: "added-album" }
      );
      return;
    }

    let addedCount = 0;
    try {
      // One batch after the other, to keep the track order
      await chunk(newTracks, MAX_TRACKS_PER_ADD).reduce(
        async (previousBatch, batch) => {
          await previousBatch;
          await APIService.addPlaylistItems(
            currentUser.auth_token!,
            getPlaylistId(playlist),
            batch
          );
          addedCount += batch.length;
        },
        Promise.resolve()
      );
      toast.success(
        <ToastMsg
          title="Added tracks"
          message={`Added ${addedCount}, skipped ${skippedCount} duplicates`}
        />,
        { toastId: "added-album" }
      );
    } catch (error) {
      handleError(error);
    }

    // Even if a later batch failed, show the tracks that were saved
    if (addedCount) {
      const addedTracks = newTracks.slice(0, addedCount);
      addedTracks.forEach((track) => addListenToBottomOfAmbientQueue(track));
      emitPlaylistChanged({
        ...playlist,
        track: [...playlist.track, ...addedTracks],
      });
      revalidator.revalidate();
    }
  };

  const deletePlaylistItem = async (trackToDelete: JSPFTrack) => {
    if (!currentUser?.auth_token) {
      alertMustBeLoggedIn();
      return;
    }
    if (!hasRightToEdit()) {
      alertNotAuthorized();
      return;
    }
    const recordingMBID = getRecordingMBIDFromJSPFTrack(trackToDelete);
    const trackIndex = findIndex(tracks, trackToDelete);
    try {
      const status = await APIService.deletePlaylistItems(
        currentUser.auth_token,
        getPlaylistId(playlist),
        recordingMBID,
        trackIndex
      );
      if (status === 200) {
        tracks.splice(trackIndex, 1);
        const newPlaylist = {
          ...playlist,
          track: [...tracks],
        };
        removeTrackFromAmbientQueue({
          track: trackToDelete,
          index: -1,
        });
        emitPlaylistChanged(newPlaylist);
        revalidator.revalidate();
      }
    } catch (error) {
      handleError(error);
    }
  };

  const movePlaylistItem = async (evt: any) => {
    if (!currentUser?.auth_token) {
      alertMustBeLoggedIn();
      return;
    }
    if (!hasRightToEdit()) {
      alertNotAuthorized();
      return;
    }
    try {
      await APIService.movePlaylistItem(
        currentUser.auth_token,
        getPlaylistId(playlist),
        evt.item.getAttribute("data-recording-mbid"),
        evt.oldIndex,
        evt.newIndex,
        1
      );
      moveAmbientQueueItem(evt);
      emitPlaylistChanged(playlist);
      revalidator.revalidate();
    } catch (error) {
      handleError(error);
      // Revert the move in state.playlist order
      const newTracks = [...playlist.track];
      // The ol' switcheroo !
      const toMoveBack = newTracks[evt.newIndex];
      newTracks[evt.newIndex] = newTracks[evt.oldIndex];
      newTracks[evt.oldIndex] = toMoveBack;

      setPlaylist({ ...playlist, track: newTracks });
    }
  };

  const moveTrackToPosition = async (trackToMove: JSPFTrack) => {
    if (!currentUser?.auth_token) {
      alertMustBeLoggedIn();
      return;
    }
    if (!hasRightToEdit()) {
      alertNotAuthorized();
      return;
    }
    const oldIndex = tracks.indexOf(trackToMove);
    if (oldIndex === -1) {
      return;
    }
    const newPosition = await NiceModal.show<number | undefined, any>(
      MoveTrackModal,
      {
        trackName: trackToMove.title || "this track",
        currentPosition: oldIndex + 1,
        trackCount: tracks.length,
      }
    );
    if (!newPosition) {
      return;
    }
    const newIndex = newPosition - 1;
    if (newIndex === oldIndex) {
      return;
    }
    try {
      await APIService.movePlaylistItem(
        currentUser.auth_token,
        getPlaylistId(playlist),
        getRecordingMBIDFromJSPFTrack(trackToMove),
        oldIndex,
        newIndex,
        1
      );
      const newTracks = [...tracks];
      newTracks.splice(oldIndex, 1);
      newTracks.splice(newIndex, 0, trackToMove);
      const newPlaylist = { ...playlist, track: newTracks };
      setPlaylist(newPlaylist);
      moveAmbientQueueItem({ oldIndex, newIndex });
      emitPlaylistChanged(newPlaylist);
      revalidator.revalidate();
    } catch (error) {
      handleError(error);
    }
  };

  const totalDurationMs = tracks
    .filter((t) => Boolean(t.duration))
    .reduce((total, track) => total + track.duration!, 0);

  const totalDurationForDisplay = formatDuration(
    intervalToDuration({ start: 0, end: totalDurationMs }),
    { format: ["days", "hours", "minutes"] }
  );

  const userHasRightToEdit = hasRightToEdit();
  const customFields = getPlaylistExtension(playlist);
  const playlistTags = getPlaylistTags(playlist);

  React.useEffect(() => {
    setAmbientQueue(tracks);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playlistProps]);

  const [showMore, setShowMore] = React.useState(false);
  const isLongDescription =
    playlist?.annotation && playlist.annotation.length > 400;
  const dragEnabled = sortKey === "default";
  return (
    <div role="main">
      <Helmet>
        <title>
          {playlist.title} by {playlist.creator}
        </title>
        <meta property="og:type" content="music.playlist" />
        <meta
          property="og:title"
          content={`${playlist.title} by ${playlist.creator} (${
            playlist.track?.length ?? 0
          } tracks) — ListenBrainz`}
        />
        <meta property="og:description" content={playlist.annotation} />
        <meta
          property="music:creator"
          content={`${LISTENBRAINZ_URI_PREFIX}user/${playlist.creator}`}
        />
        {totalDurationMs && (
          <meta
            property="music:duration"
            content={String(totalDurationMs / 1000)}
          />
        )}
        <meta property="og:url" content={playlist.identifier} />
      </Helmet>
      <div className="entity-page-header flex">
        <div
          className="cover-art"
          // eslint-disable-next-line react/no-danger
          dangerouslySetInnerHTML={{
            __html: DOMPurify.sanitize(
              coverArt ??
                "<img src='/static/img/cover-art-placeholder.jpg'></img>"
            ),
          }}
          title={`Cover art for ${playlist.title}`}
        />
        <div
          className="playlist-info"
          style={showMore ? { maxHeight: "fit-content" } : {}}
        >
          <h1>{playlist.title}</h1>
          <div className="details h4">
            <div>
              {customFields?.public ? "Public " : "Private "}
              playlist by{" "}
              <Link
                to={sanitizeUrl(
                  `/user/${encodeURIComponent(playlist.creator)}/playlists/`
                )}
              >
                {playlist.creator}
              </Link>
            </div>
          </div>
          <div className="details h4">
            {playlistTags.length > 0 && (
              <div className="playlist-tags-row playlist-header-tags">
                {playlistTags.map((tag) => (
                  <span key={tag} className="playlist-tag-badge">
                    {tag}
                  </span>
                ))}
              </div>
            )}
            <div>
              {customFields?.collaborators &&
                Boolean(customFields.collaborators.length) && (
                  <div>
                    With the help of:&ensp;
                    {customFields.collaborators.map((collaborator, index) => (
                      <React.Fragment key={collaborator}>
                        <Link
                          to={sanitizeUrl(
                            `/user/${encodeURIComponent(collaborator)}/`
                          )}
                        >
                          {collaborator}
                        </Link>
                        {index < (customFields?.collaborators?.length ?? 0) - 1
                          ? ", "
                          : ""}
                      </React.Fragment>
                    ))}
                  </div>
                )}
            </div>
            <div>
              {playlist.track?.length}{" "}
              {playlist.track?.length === 1 ? "track" : "tracks"}
              {totalDurationForDisplay && (
                <>&nbsp;-&nbsp;{totalDurationForDisplay}</>
              )}
            </div>
            <small className="form-text">
              Created: {new Date(playlist.date).toLocaleString()}
            </small>
            {customFields?.last_modified_at && (
              <small className="form-text">
                Last modified:{" "}
                {new Date(customFields.last_modified_at).toLocaleString()}
              </small>
            )}
            {customFields?.copied_from && (
              <small className="form-text">
                Copied from:
                <a href={sanitizeUrl(customFields.copied_from)}>
                  {customFields.copied_from.substr(PLAYLIST_URI_PREFIX.length)}
                </a>
              </small>
            )}
          </div>
          {playlist.annotation && (
            <div className="description">
              <div
                className={`${isLongDescription ? "text-summary long" : ""} ${
                  showMore ? "expanded" : ""
                }`}
                // eslint-disable-next-line react/no-danger
                dangerouslySetInnerHTML={{
                  __html: DOMPurify.sanitize(playlist.annotation),
                }}
              />
              {isLongDescription && (
                <button
                  className="btn btn-link pull-right"
                  type="button"
                  onClick={() => setShowMore(!showMore)}
                >
                  {showMore ? "Show Less" : "Show More"}
                </button>
              )}
            </div>
          )}
        </div>
        <div className="right-side">
          <div className="entity-rels">
            <Dropdown>
              <Dropdown.Toggle
                as="button"
                className="btn btn-info"
                id="playlistOptionsDropdown"
              >
                <FontAwesomeIcon icon={faCog as IconProp} title="Options" />
                &nbsp;Options
              </Dropdown.Toggle>
              <PlaylistMenu
                playlist={playlist}
                coverArtGridOptions={coverArtGridOptions}
                currentCoverArt={currentCoverArt}
                onPlaylistSaved={onPlaylistSave}
                onPlaylistDeleted={onDeletePlaylist}
                disallowEmptyPlaylistExport
              />
            </Dropdown>
            {customFields?.public && (
              <button
                type="button"
                className="btn btn-icon btn-info btn-sm atom-button"
                title="Subscribe to syndication feed (Atom)"
                onClick={() => {
                  NiceModal.show(SyndicationFeedModal, {
                    feedTitle: `Playlist - ${playlist.title}`,
                    options: [],
                    baseUrl: `${getBaseUrl()}/syndication-feed/playlist/${getPlaylistId(
                      playlist
                    )}`,
                  });
                }}
              >
                <FontAwesomeIcon icon={faRss} size="sm" fixedWidth />
              </button>
            )}
          </div>
        </div>
      </div>
      <div
        id="playlist"
        data-testid="playlist"
        className="col-md-8 offset-md-2"
      >
        <div className="header">
          <div className="playlist-tracks-header">
            <h3 className="header-with-line">Tracks</h3>
            <div className="playlist-tracks-header-controls">
              <div className="playlist-sort-controls">
                <label htmlFor="playlistTrackSort" className="text-muted">
                  Sort By:
                </label>
                <select
                  id="playlistTrackSort"
                  className="form-select"
                  style={{ width: "auto" }}
                  aria-label="Sort playlist tracks by"
                  value={sortKey}
                  onChange={(e) =>
                    setTrackSortOption(e.target.value as TrackSortKey)
                  }
                >
                  <option value="default">Default</option>
                  <option value="recently_added">Recently Added</option>
                  <option value="title">Title (A-Z)</option>
                  <option value="artist">Artist (A-Z)</option>
                  <option value="shuffle">Shuffle</option>
                </select>
              </div>
              {Boolean(playlist.track?.length) && (
                <button
                  type="button"
                  className="btn btn-info btn-rounded play-tracks-button"
                  title="Play all tracks"
                  onClick={() => {
                    window.postMessage(
                      {
                        brainzplayer_event: "play-ambient-queue",
                        payload: displayedTracks,
                      },
                      window.location.origin
                    );
                  }}
                >
                  <FontAwesomeIcon icon={faPlayCircle} fixedWidth /> Play all
                </button>
              )}
            </div>
          </div>
        </div>
        {userHasRightToEdit && tracks && tracks.length > 10 && (
          <div className="text-center">
            <button
              className="btn btn-primary"
              type="button"
              style={{ marginBottom: "1em" }}
              onClick={() => {
                searchInputRef.current?.focus();
              }}
            >
              <FontAwesomeIcon icon={faPlusCircle as IconProp} />
              &nbsp;&nbsp;Add a track
            </button>
          </div>
        )}
        <div id="listens row">
          {tracks && tracks.length > 0 ? (
            (() => {
              const trackRows = displayedTracks.map(
                (track: JSPFTrack, index) => (
                  <PlaylistItemCard
                    key={`${track.id}-${index.toString()}`}
                    canEdit={userHasRightToEdit}
                    dragEnabled={dragEnabled}
                    track={track}
                    removeTrackFromPlaylist={deletePlaylistItem}
                    moveTrackToPosition={
                      tracks.length > 1 ? moveTrackToPosition : undefined
                    }
                  />
                )
              );

              if (!dragEnabled) {
                return trackRows;
              }

              return (
                <ReactSortable
                  handle=".drag-handle"
                  list={displayedTracks as (JSPFTrack & { id: string })[]}
                  onEnd={movePlaylistItem}
                  setList={(newState) =>
                    setPlaylist({ ...playlist, track: newState })
                  }
                >
                  {trackRows}
                </ReactSortable>
              );
            })()
          ) : (
            <div className="lead text-center">
              <p>Nothing in this playlist yet</p>
            </div>
          )}
          {userHasRightToEdit && (
            <Card className="listen-card row" id="add-track">
              <span>
                <FontAwesomeIcon icon={faPlusCircle as IconProp} />
                &nbsp;&nbsp;Add tracks
              </span>
              <SearchTrackOrMBID
                ref={searchInputRef}
                autofocus={false}
                onSelectRecording={addTrack}
                switchMode={addAlbum}
                onUnknownMBID={addAlbum}
                placeholder="Track name, or track/release URL or MBID"
                expectedPayload="trackmetadata"
              />
            </Card>
          )}
        </div>
      </div>
    </div>
  );
}
