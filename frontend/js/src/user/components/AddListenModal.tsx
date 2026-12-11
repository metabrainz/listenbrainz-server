import React, { useCallback, useContext, useState } from "react";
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
import AddManualListen from "./AddManualListen";
import Pill from "../../components/Pill";

enum SubmitListenType {
  "track",
  "album",
  "manual",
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
  const [initialText, setInitialText] = useState("");
  const [entryVersion, setEntryVersion] = useState(0);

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
            setSelectedListens([]);
            setInitialText("");
            setEntryVersion((version) => version + 1);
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
    ]
  );

  const selectMode = useCallback(
    (mode: SubmitListenType, text = "") => {
      if (mode !== listenOption) {
        setSelectedListens([]);
        setInitialText(text);
        setListenOption(mode);
      }
    },
    [listenOption]
  );

  const switchSearchMode = useCallback(
    (url: string) => {
      const mode =
        listenOption === SubmitListenType.track
          ? SubmitListenType.album
          : SubmitListenType.track;
      selectMode(mode, url);
    },
    [listenOption, selectMode]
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
          <div
            className="add-listen-header"
            role="group"
            aria-label="Entry mode"
          >
            <Pill
              active={listenOption === SubmitListenType.track}
              aria-pressed={listenOption === SubmitListenType.track}
              onClick={() => selectMode(SubmitListenType.track)}
              type="secondary"
            >
              Add track
            </Pill>
            <Pill
              active={listenOption === SubmitListenType.album}
              aria-pressed={listenOption === SubmitListenType.album}
              onClick={() => selectMode(SubmitListenType.album)}
              type="secondary"
            >
              Add album
            </Pill>
            <Pill
              active={listenOption === SubmitListenType.manual}
              aria-pressed={listenOption === SubmitListenType.manual}
              onClick={() => selectMode(SubmitListenType.manual)}
              type="secondary"
            >
              Manual entry
            </Pill>
          </div>
          <div key={entryVersion}>
            {listenOption === SubmitListenType.track && (
              <AddSingleListen
                onPayloadChange={setSelectedListens}
                switchMode={switchSearchMode}
                onManualEntry={(query) =>
                  selectMode(SubmitListenType.manual, query)
                }
                initialText={initialText}
              />
            )}
            {listenOption === SubmitListenType.album && (
              <AddAlbumListens
                onPayloadChange={setSelectedListens}
                switchMode={switchSearchMode}
                initialText={initialText}
              />
            )}
            {listenOption === SubmitListenType.manual && (
              <AddManualListen
                initialTitle={initialText}
                onPayloadChange={setSelectedListens}
              />
            )}
          </div>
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
