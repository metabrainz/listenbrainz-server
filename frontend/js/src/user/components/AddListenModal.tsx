import React, { useCallback, useContext, useState, useRef } from "react";
import DateTimePicker from "react-datetime-picker/dist/entry.nostyle";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { IconProp } from "@fortawesome/fontawesome-svg-core";
import { faCalendar } from "@fortawesome/free-regular-svg-icons";
import NiceModal, { useModal, bootstrapDialog } from "@ebay/nice-modal-react";
import { Modal } from "react-bootstrap";
import { toast } from "react-toastify";
import { add } from "date-fns";
import { get } from "lodash";
import GlobalAppContext from "../../utils/GlobalAppContext";
import { convertDateToUnixTimestamp } from "../../utils/utils";
import { ToastMsg } from "../../notifications/Notifications";
import buildAuthUrl from "../../utils/auth";
import AddSingleListen from "./AddSingleListen";
import AddAlbumListens from "./AddAlbumListens";
import Pill from "../../components/Pill";

enum SubmitListenType {
  "track",
  "album",
}
export type MBTrackWithAC = MusicBrainzTrack & WithArtistCredits;

export function getListenFromRecording(
  recording: MusicBrainzRecordingWithReleasesAndRGs,
  date?: Date,
  release?: MusicBrainzRelease & WithReleaseGroup
): Listen {
  const releaseOrCanonical = release ?? recording.releases[0];
  const listen: Listen = {
    listened_at: date ? convertDateToUnixTimestamp(date) : 0,
    track_metadata: {
      artist_name:
        recording["artist-credit"]
          ?.map((artist) => `${artist.name}${artist.joinphrase}`)
          .join("") ?? "",
      track_name: recording.title,
      release_name: releaseOrCanonical?.title,
      additional_info: {
        release_mbid: releaseOrCanonical?.id,
        release_group_mbid: releaseOrCanonical?.["release-group"]?.id,
        recording_mbid: recording.id,
        submission_client: "listenbrainz web",
        artist_mbids: recording["artist-credit"].map((ac) => ac.artist.id),
      },
    },
  };
  if (recording.length) {
    // Cannot send a `null` duration
    listen.track_metadata.additional_info!.duration_ms = recording.length;
  }
  return listen;
}

export const getListenFromTrack = (
  track: MusicBrainzTrack & WithArtistCredits,
  date: Date,
  release?: MusicBrainzRelease
): Listen => {
  const listen: Listen = {
    listened_at: convertDateToUnixTimestamp(date),
    track_metadata: {
      track_name: track.title,
      artist_name:
        track["artist-credit"]
          ?.map((artist) => `${artist.name}${artist.joinphrase}`)
          .join("") ?? "",
      additional_info: {
        recording_mbid: track.recording.id,
        submission_client: "listenbrainz web",
        track_mbid: track.id,
        tracknumber: track.number,
        artist_mbids: track["artist-credit"].map((ac) => ac.artist.id),
      },
    },
  };
  if (track.length) {
    // Cannot send a `null` duration
    listen.track_metadata.additional_info!.duration_ms = track.length;
  } else if (track.recording.length) {
    // Cannot send a `null` duration
    listen.track_metadata.additional_info!.duration_ms = track.recording.length;
  }
  if (release) {
    listen.track_metadata.additional_info!.release_mbid = release.id;
    listen.track_metadata.release_name = release.title;
  }
  return listen;
};
// Use a default of 1 minute for the track length if not available in metadata
export const DEFAULT_TRACK_LENGTH_SECONDS = 60;

export default NiceModal.create(() => {
  const modal = useModal();
  const { APIService, currentUser } = useContext(GlobalAppContext);
  const { auth_token } = currentUser;
  const [listenOption, setListenOption] = useState<SubmitListenType>(
    SubmitListenType.track
  );
  const [selectedListens, setSelectedListens] = useState<Listen[]>([]);
  const [useNow, setUseNow] = useState(true);
  const [selectedDate, setSelectedDate] = useState(new Date());
  const [invertOrder, setInvertOrder] = useState(false);
  const [keepModalOpen, setKeepModalOpen] = useState(false);
  // Used for the automatic switching and search trigger if pasting URL for another entity type
  const [textToSearch, setTextToSearch] = useState<string>();
  const addSingleListenRef = useRef<{ reset: () => void }>(null);
  const addAlbumListensRef = useRef<{ reset: () => void }>(null);

  const handleError = useCallback(
    (error: string | Error, title?: string): void => {
      if (!error) {
        return;
      }
      toast.error(
        <ToastMsg
          title={title || "Error"}
          message={typeof error === "object" ? error.message : error.toString()}
        />,
        { toastId: "add-listen-error" }
      );
    },
    []
  );

  const submitListens = useCallback(
    async (e?: React.FormEvent<HTMLFormElement>) => {
      if (e) e.preventDefault();
      if (auth_token) {
        let payload: Listen[] = [];
        const listenType: ListenType =
          selectedListens?.length <= 1 ? "single" : "import";
        const now = new Date();
        const date = useNow ? now : selectedDate;
        // The picker's maxDate can incorrectly exclude 12 AM or 12 PM.
        if (date > now) {
          handleError("Choose a timestamp that is not in the future.");
          return;
        }
        if (selectedListens?.length) {
          let orderedSelectedListens = [...selectedListens];
          if (invertOrder) {
            orderedSelectedListens = orderedSelectedListens.reverse();
          }
          let cumulativeDateTime = date;

          payload = orderedSelectedListens.map((listen) => {
            // Now we need to set the listening time for each listen
            const modifiedListen = { ...listen };
            const durationMS = get(
              modifiedListen,
              "track_metadata.additional_info.duration_ms"
            );
            const timeToAdd =
              (durationMS && durationMS / 1000) ??
              modifiedListen.track_metadata.additional_info?.duration ??
              DEFAULT_TRACK_LENGTH_SECONDS;
            // We either use the previous value of cumulativeDateTime,
            // or if inverting listening order directly use the new value newTime
            const newTime = add(cumulativeDateTime, {
              seconds: invertOrder ? -timeToAdd : timeToAdd,
            });
            if (invertOrder) {
              modifiedListen.listened_at = convertDateToUnixTimestamp(newTime);
            } else {
              modifiedListen.listened_at = convertDateToUnixTimestamp(
                cumulativeDateTime
              );
            }
            // Then we assign the new time value for the next iteration
            cumulativeDateTime = newTime;
            return modifiedListen;
          });
        }
        if (!payload?.length) {
          return;
        }
        const listenOrListens = payload.length > 1 ? "listens" : "listen";
        try {
          const response = await APIService.submitListens(
            auth_token,
            listenType,
            payload
          );
          await APIService.checkStatus(response);

          toast.success(
            <ToastMsg
              title="Success"
              message={`You added ${payload.length} ${listenOrListens}`}
            />,
            { toastId: "added-listens-success" }
          );

          if (!keepModalOpen) {
            modal.hide();
          } else {
            // Reset the form state but keep the modal open
            setSelectedListens([]);
            setTextToSearch("");
            if (listenOption === SubmitListenType.track) {
              addSingleListenRef.current?.reset();
            } else if (listenOption === SubmitListenType.album) {
              addAlbumListensRef.current?.reset();
            }
          }
        } catch (error) {
          handleError(
            error,
            `Error while submitting ${payload.length} ${listenOrListens}`
          );
        }
      } else {
        toast.error(
          <ToastMsg
            title="You need to be logged in to submit listens"
            message={<a href={buildAuthUrl("login")}>Log in here</a>}
          />,
          { toastId: "auth-error" }
        );
      }
    },
    [
      auth_token,
      selectedListens,
      useNow,
      selectedDate,
      invertOrder,
      APIService,
      modal,
      handleError,
      keepModalOpen,
      listenOption,
      addSingleListenRef,
      addAlbumListensRef,
    ]
  );

  const switchMode = React.useCallback(
    (pastedURL: string) => {
      if (listenOption === SubmitListenType.track) {
        setListenOption(SubmitListenType.album);
      } else if (listenOption === SubmitListenType.album) {
        setListenOption(SubmitListenType.track);
      }
      setTimeout(() => {
        // Trigger search in the inner (grandchild) search input component by modifying the textToSearch prop in child component
        // Give it some time to allow re-render and trigger search in the correct child component
        setTextToSearch(pastedURL);
      }, 200);
      setTimeout(() => {
        // Reset text trigger
        setTextToSearch("");
      }, 500);
    },
    [listenOption]
  );

  const userLocale = navigator.languages?.length
    ? navigator.languages[0]
    : navigator.language;

  return (
    <Modal
      {...bootstrapDialog(modal)}
      title="Add Listens"
      id="AddListenModal"
      aria-labelledby="AddListenModalLabel"
    >
      <Modal.Header closeButton>
        <Modal.Title id="AddListenModalLabel">Add Listens</Modal.Title>
      </Modal.Header>
      <form onSubmit={submitListens}>
        <Modal.Body>
          <div className="add-listen-header">
            <Pill
              active={listenOption === SubmitListenType.track}
              onClick={() => {
                setListenOption(SubmitListenType.track);
              }}
              type="secondary"
            >
              Add track
            </Pill>
            <Pill
              active={listenOption === SubmitListenType.album}
              onClick={() => {
                setListenOption(SubmitListenType.album);
              }}
              type="secondary"
            >
              Add album
            </Pill>
          </div>
          {listenOption === SubmitListenType.track && (
            <AddSingleListen
              ref={addSingleListenRef}
              onPayloadChange={setSelectedListens}
              switchMode={switchMode}
              initialText={textToSearch}
              onSearchTextChange={setTextToSearch}
            />
          )}
          {listenOption === SubmitListenType.album && (
            <AddAlbumListens
              onPayloadChange={setSelectedListens}
              switchMode={switchMode}
              initialText={textToSearch}
              onSearchTextChange={setTextToSearch}
            />
          )}
          <hr />
          <div className="timestamp">
            <h5>Timestamp</h5>
            <div className="timestamp-entities">
              <Pill
                active={invertOrder === false}
                onClick={() => {
                  setInvertOrder(false);
                }}
                type="secondary"
              >
                Starts at:
              </Pill>
              <Pill
                active={invertOrder === true}
                onClick={() => {
                  setInvertOrder(true);
                }}
                type="secondary"
              >
                Finishes at:
              </Pill>
              <DateTimePicker
                className="timestamp-date-picker"
                value={selectedDate}
                onChange={(newDateTimePickerValue: Date) => {
                  setSelectedDate(newDateTimePickerValue);
                  setUseNow(false);
                }}
                calendarIcon={<FontAwesomeIcon icon={faCalendar as IconProp} />}
                clearIcon={null}
                format={userLocale ? undefined : "yyyy-MM-dd hh:mm:ss"}
                locale={userLocale}
                maxDetail="second"
              />
              <Pill
                active={useNow}
                onClick={() => {
                  setUseNow(true);
                  setSelectedDate(new Date());
                }}
                type="secondary"
              >
                Now
              </Pill>
            </div>
          </div>
        </Modal.Body>
        <Modal.Footer className="d-flex align-items-center gap-3">
          <div style={{ flex: 1 }}>
            <label style={{ userSelect: "none", cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={keepModalOpen}
                onChange={(e) => setKeepModalOpen(e.target.checked)}
                style={{ marginRight: "0.5em" }}
              />
              Add another
            </label>
          </div>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={modal.hide}
          >
            Close
          </button>
          <button
            type="submit"
            className="btn btn-success"
            disabled={!selectedListens?.length}
          >
            Submit {selectedListens.length ?? 0} listen
            {selectedListens.length > 1 ? "s" : ""}
          </button>
        </Modal.Footer>
      </form>
    </Modal>
  );
});
