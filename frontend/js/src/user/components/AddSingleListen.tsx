import React, {
  useEffect,
  useRef,
  useState,
  forwardRef,
  useImperativeHandle,
} from "react";
import {
  faChevronDown,
  faTimesCircle,
} from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import ListenControl from "../../common/listens/ListenControl";
import ListenCard from "../../common/listens/ListenCard";
import SearchTrackOrMBID from "../../utils/SearchTrackOrMBID";
import { getListenFromRecording } from "./AddListenModal";
import ReleaseCard from "../../explore/fresh-releases/components/ReleaseCard";

const manualTrackFields = [
  { name: "track_name", label: "Track title", required: true },
  { name: "artist_name", label: "Artist", required: true },
  { name: "release_name", label: "Album (optional)", required: false },
] as const;

interface AddSingleListenProps {
  onPayloadChange: (listens: Listen[]) => void;
  switchMode: (text: string) => void;
  initialText?: string;
  onSearchTextChange?: (text: string) => void;
}

const AddSingleListen = forwardRef(function AddSingleListen(
  {
    onPayloadChange,
    switchMode,
    initialText,
    onSearchTextChange,
  }: AddSingleListenProps,
  ref
) {
  const [selectedRecordings, setSelectedRecordings] = useState<
    MusicBrainzRecordingWithReleasesAndRGs[]
  >([]);
  const [selectedReleases, setSelectedReleases] = useState<{
    [recording_mbid: string]:
      | (MusicBrainzRelease & WithReleaseGroup)
      | undefined;
  }>({});

  const [manualTrack, setManualTrack] = useState<TrackMetadata | null>(null);
  const searchInputRef = useRef<SearchInputImperativeHandle>(null);
  const manualTitleRef = useRef<HTMLInputElement>(null);
  const enteringManually = manualTrack !== null;

  useEffect(() => {
    if (enteringManually) manualTitleRef.current?.focus();
  }, [enteringManually]);

  const initialTextRef = useRef(initialText);
  React.useEffect(() => {
    // Trigger search manually if auto-switching from album to recording search
    if (initialText && initialTextRef.current !== initialText) {
      searchInputRef.current?.triggerSearch(initialText);
      initialTextRef.current = initialText;
    }
    return () => {
      initialTextRef.current = undefined;
    };
  }, [initialText]);

  useImperativeHandle(ref, () => ({
    reset: () => {
      setSelectedRecordings([]);
      setSelectedReleases({});
      setManualTrack(null);
      searchInputRef.current?.reset();
    },
  }));

  const removeRecording = (recordingMBID: string) => {
    setSelectedRecordings((prevRecordings) =>
      prevRecordings.filter((rec) => rec.id !== recordingMBID)
    );
    setSelectedReleases((prevReleases) => {
      const copy = { ...prevReleases };
      delete copy[recordingMBID];
      return copy;
    });
  };

  const selectRecording = (
    newSelectedRecording: MusicBrainzRecordingWithReleasesAndRGs
  ) => {
    setSelectedRecordings((prevRecordings) => [
      ...prevRecordings,
      newSelectedRecording,
    ]);
    if (newSelectedRecording.releases?.length === 1) {
      setSelectedReleases((prevReleases) => ({
        ...prevReleases,
        [newSelectedRecording.id]: newSelectedRecording.releases[0],
      }));
    } else {
      setSelectedReleases((prevReleases) => {
        const copy = { ...prevReleases };
        delete copy[newSelectedRecording.id];
        return copy;
      });
    }
  };

  useEffect(() => {
    const listens = selectedRecordings.map((recording) =>
      getListenFromRecording(
        recording,
        new Date(),
        selectedReleases?.[recording.id]
      )
    );
    if (manualTrack) {
      const title = manualTrack.track_name.trim();
      const artist = manualTrack.artist_name.trim();
      const album = manualTrack.release_name?.trim();
      if (!title || !artist) {
        onPayloadChange([]);
        return;
      }
      listens.push({
        listened_at: 0,
        track_metadata: {
          track_name: title,
          artist_name: artist,
          ...(album && { release_name: album }),
          additional_info: { submission_client: "listenbrainz web" },
        },
      });
    }
    onPayloadChange(listens);
  }, [selectedRecordings, selectedReleases, manualTrack, onPayloadChange]);

  return (
    <div>
      <SearchTrackOrMBID
        ref={searchInputRef}
        expectedPayload="recording"
        onSelectRecording={selectRecording}
        switchMode={switchMode}
        requiredInput={!enteringManually && selectedRecordings.length === 0}
        defaultValue={initialText}
        onSearchTextChange={onSearchTextChange}
        onManualEntry={
          enteringManually
            ? undefined
            : () => setManualTrack({ track_name: "", artist_name: "" })
        }
      />
      {manualTrack && (
        <fieldset className="mt-3">
          <legend>Enter track details manually</legend>
          {manualTrackFields.map(({ name, label, required }) => {
            const id = `manual-track-${name}`;
            return (
              <div className="mb-3" key={name}>
                <label className="form-label" htmlFor={id}>
                  {label}
                </label>
                <input
                  className="form-control"
                  id={id}
                  ref={name === "track_name" ? manualTitleRef : undefined}
                  type="text"
                  value={manualTrack[name] ?? ""}
                  onChange={(event) =>
                    setManualTrack({
                      ...manualTrack,
                      [name]: event.target.value,
                    })
                  }
                  required={required}
                />
              </div>
            );
          })}
          <button
            className="btn btn-link p-0"
            type="button"
            onClick={() => {
              setManualTrack(null);
              searchInputRef.current?.focus();
            }}
          >
            Cancel manual entry
          </button>
        </fieldset>
      )}
      <div className="track-info">
        <div className="content">
          {selectedRecordings?.map((recording, index) => {
            const listen = getListenFromRecording(
              recording,
              new Date(),
              selectedReleases?.[recording.id]
            );
            return (
              <div key={recording.id}>
                <ListenCard
                  listen={listen}
                  showTimestamp={false}
                  showUsername={false}
                  // eslint-disable-next-line react/jsx-no-useless-fragment
                  feedbackComponent={<></>}
                  compact
                  additionalActions={
                    <ListenControl
                      buttonClassName="btn btn-transparent"
                      text=""
                      title="Reset"
                      icon={faTimesCircle}
                      iconSize="lg"
                      action={() => {
                        removeRecording(recording.id);
                        searchInputRef?.current?.focus();
                      }}
                    />
                  }
                />
                {recording?.releases?.length > 1 && (
                  <>
                    <h5
                      data-bs-toggle="collapse"
                      data-bs-target={`#collapsible-${recording.id}`}
                      aria-controls={`collapsible-${recording.id}`}
                      className="header-with-line collapsed"
                      style={{
                        gap: "5px",
                        marginBottom: "0.5em",
                        alignItems: "center",
                        cursor: "pointer",
                      }}
                      id="select-release"
                    >
                      Choose from {recording?.releases?.length} releases&nbsp;
                      <small>(optional)</small>&nbsp;
                      <FontAwesomeIcon icon={faChevronDown} size="xs" />
                    </h5>
                    <div
                      className="collapse"
                      id={`collapsible-${recording.id}`}
                    >
                      <div className="form-text">
                        Too many choices? See more details{" "}
                        <a
                          href={`https://musicbrainz.org/recording/${recording.id}`}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          on MusicBrainz
                        </a>
                        .
                      </div>
                      <div className="release-cards-grid">
                        {recording.releases.map((release) => {
                          const releaseGroup = release["release-group"];
                          return (
                            <span
                              data-bs-toggle="collapse"
                              data-bs-target={`#collapsible-${recording.id}`}
                              key={release.id}
                            >
                              <ReleaseCard
                                key={release.id}
                                onClick={() => {
                                  setSelectedReleases((prevReleases) => ({
                                    ...prevReleases,
                                    [recording.id]: release,
                                  }));
                                }}
                                releaseName={release.title}
                                releaseDate={release.date}
                                dateFormatOptions={{
                                  year: "numeric",
                                  month: "short",
                                }}
                                releaseMBID={release.id}
                                releaseGroupMBID={releaseGroup?.id}
                                artistCreditName={recording["artist-credit"]
                                  ?.map(
                                    (artist) =>
                                      `${artist.name}${artist.joinphrase}`
                                  )
                                  .join("")}
                                artistCredits={recording["artist-credit"].map(
                                  (ac) => ({
                                    artist_credit_name: ac.name,
                                    artist_mbid: ac.artist.id,
                                    join_phrase: ac.joinphrase,
                                  })
                                )}
                                artistMBIDs={recording["artist-credit"]?.map(
                                  (ac) => ac.artist.id
                                )}
                                releaseTypePrimary={
                                  releaseGroup?.["primary-type"]
                                }
                                releaseTypeSecondary={releaseGroup?.[
                                  "secondary-types"
                                ].join("+")}
                                caaID={null}
                                caaReleaseMBID={release.id}
                                showTags={false}
                                showArtist
                                showReleaseTitle
                                showInformation
                              />
                            </span>
                          );
                        })}
                      </div>
                    </div>
                  </>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
});

export default AddSingleListen;
