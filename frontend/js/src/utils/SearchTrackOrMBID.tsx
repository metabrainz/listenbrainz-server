import { faSpinner, faTimesCircle } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { isFunction, throttle } from "lodash";
import React, {
  forwardRef,
  useCallback,
  useContext,
  useEffect,
  useImperativeHandle,
  useMemo,
  useRef,
  useState,
} from "react";
import { toast } from "react-toastify";
import { ToastMsg } from "../notifications/Notifications";
import GlobalAppContext from "./GlobalAppContext";
import DropdownRef from "./Dropdown";
import {
  LB_ALBUM_MBID_REGEXP,
  LB_RELEASE_MBID_REGEXP,
  LB_RECORDING_MBID_REGEXP,
  MB_RECORDING_MBID_REGEXP,
  MB_RELEASE_GROUP_MBID_REGEXP,
  MB_RELEASE_MBID_REGEXP,
  UUID_REGEXP,
} from "./constants";

const THROTTLE_MILLISECONDS = 1500;

type PayloadType = "trackmetadata" | "recording";
// Allow for returning results of two different types while maintaining
// type safety, depending on the value of expectedPayload
type ConditionalReturnValue =
  | {
      onSelectRecording: (
        selectedRecording: MusicBrainzRecordingWithReleasesAndRGs
      ) => void;
      expectedPayload: "recording";
    }
  | {
      onSelectRecording: (selectedRecording: TrackMetadata) => void;
      expectedPayload: "trackmetadata";
    };

type SearchTrackOrMBIDProps = {
  autofocus?: boolean;
  defaultValue?: string;
  expectedPayload: PayloadType;
  switchMode?: (text: string) => void;
  requiredInput?: boolean;
  onSearchTextChange?: (text: string) => void;
  onManualEntry?: (query: string) => void;
  // Called for a bare MBID that is not a recording, e.g. a release MBID
  onUnknownMBID?: (mbid: string) => void;
  placeholder?: string;
} & ConditionalReturnValue;

const SearchTrackOrMBID = forwardRef<
  SearchInputImperativeHandle,
  SearchTrackOrMBIDProps
>(function SearchTrackOrMBID(
  {
    onSelectRecording,
    expectedPayload,
    defaultValue,
    autofocus = true,
    switchMode,
    requiredInput = true,
    onSearchTextChange,
    onManualEntry,
    onUnknownMBID,
    placeholder = "Track name or MusicBrainz URL/MBID",
  }: SearchTrackOrMBIDProps,
  inputRefForParent
) {
  const { APIService } = useContext(GlobalAppContext);
  const { lookupMBRecording } = APIService;
  const dropdownRef = DropdownRef();
  const [inputValue, setInputValue] = useState(defaultValue ?? "");
  const [searchResults, setSearchResults] = useState<Array<ACRMSearchResult>>(
    []
  );
  const [noResultsQuery, setNoResultsQuery] = useState("");
  const [selectedIndex, setSelectedIndex] = useState(-1);
  const inputRefLocal = useRef<HTMLInputElement>(null);
  const [loading, setLoading] = useState(false);

  const reset = useCallback(() => {
    setInputValue("");
    setSearchResults([]);
    setNoResultsQuery("");
    setSelectedIndex(-1);
    setLoading(false);
    inputRefLocal?.current?.focus();
  }, []);

  // Allow parents to focus on input
  useImperativeHandle(
    inputRefForParent,
    () => ({
      focus() {
        inputRefLocal?.current?.focus();
      },
      triggerSearch(newText: string) {
        setInputValue(newText);
      },
      reset,
    }),
    [reset]
  );

  // Autofocus once on load
  useEffect(() => {
    if (autofocus) {
      setTimeout(() => {
        inputRefLocal?.current?.focus();
      }, 500);
    }
  }, [autofocus]);

  const handleError = useCallback(
    (error: string | Error, title?: string): void => {
      if (!error) {
        return;
      }
      toast.error(
        <ToastMsg
          title={title || "Error"}
          message={typeof error === "object" ? error.message : error}
        />,
        { toastId: "search-error" }
      );
    },
    []
  );

  const throttledSearchTrack = useMemo(
    () =>
      throttle(
        async (searchString: string, signal: AbortSignal) => {
          if (signal.aborted) return;
          try {
            const response = await fetch(
              "https://labs.api.listenbrainz.org/recording-search/json",
              {
                method: "POST",
                body: JSON.stringify([{ query: searchString }]),
                signal,
                headers: {
                  "Content-type": "application/json; charset=UTF-8",
                },
              }
            );

            if (!response.ok) {
              throw new Error(
                "Could not search for recordings. Please try again."
              );
            }
            const results = await response.json();
            if (!Array.isArray(results)) {
              throw new Error("Unexpected recording search response.");
            }
            if (!signal.aborted) {
              setSearchResults(results);
              setNoResultsQuery(results.length === 0 ? searchString : "");
            }
          } catch (error) {
            if (!signal.aborted) handleError(error);
          } finally {
            if (!signal.aborted) setLoading(false);
          }
        },
        THROTTLE_MILLISECONDS,
        { leading: false, trailing: true }
      ),
    [handleError, setSearchResults]
  );

  const throttledHandleValidMBID = useMemo(
    () =>
      throttle(
        async (input: string, canonicalReleaseMBID?: string) => {
          let newRecordingMBID =
            MB_RECORDING_MBID_REGEXP.exec(input)?.[1] ??
            LB_RECORDING_MBID_REGEXP.exec(input)?.[1] ??
            UUID_REGEXP.exec(input)?.[0];
          if (!newRecordingMBID) {
            return;
          }
          newRecordingMBID = newRecordingMBID?.toLowerCase();
          try {
            const recordingLookupResponse = (await lookupMBRecording(
              newRecordingMBID,
              "artists+releases+release-groups"
            )) as MusicBrainzRecordingWithReleasesAndRGs;

            const canonicalReleaseIndex = recordingLookupResponse.releases.findIndex(
              (r) => r.id === canonicalReleaseMBID
            );
            if (canonicalReleaseIndex !== -1) {
              // sort the canonical release as #1, for use in
              const canonicalRelease = recordingLookupResponse.releases.splice(
                canonicalReleaseIndex,
                1
              );
              recordingLookupResponse.releases.unshift(canonicalRelease[0]);
            }
            if (expectedPayload === "recording") {
              onSelectRecording(recordingLookupResponse);
            } else {
              const newMetadata: TrackMetadata = {
                track_name: recordingLookupResponse.title,
                artist_name: recordingLookupResponse["artist-credit"]
                  .map((ac) => ac.name + ac.joinphrase)
                  .join(""),
                additional_info: {
                  duration_ms: recordingLookupResponse.length,
                  artist_mbids: recordingLookupResponse["artist-credit"].map(
                    (ac) => ac.artist.id
                  ),
                  release_artist_names: recordingLookupResponse[
                    "artist-credit"
                  ].map((ac) => ac.artist.name),
                  recording_mbid: recordingLookupResponse.id,
                  release_mbid: recordingLookupResponse.releases[0]?.id,
                },
              };
              onSelectRecording(newMetadata);
            }
          } catch (error) {
            // Only a 404 means this MBID is not a recording (maybe a release);
            // other failures (timeouts, 429, 503...) are reported as errors
            if (
              onUnknownMBID &&
              UUID_REGEXP.test(input) &&
              error?.response?.status === 404
            ) {
              onUnknownMBID(newRecordingMBID);
              return;
            }
            handleError(
              `We could not find a recording on MusicBrainz with the MBID ${newRecordingMBID} ('${error.message}')`,
              "Could not find recording"
            );
            setInputValue("");
          } finally {
            setLoading(false);
          }
          setSearchResults([]);
        },
        THROTTLE_MILLISECONDS,
        { leading: false, trailing: true }
      ),
    [
      lookupMBRecording,
      expectedPayload,
      onSelectRecording,
      onUnknownMBID,
      handleError,
    ]
  );

  const selectSearchResult = (track: ACRMSearchResult) => {
    if (expectedPayload === "recording") {
      // Expecting a recording, fetch it so we can return it
      throttledHandleValidMBID(track.recording_mbid, track.release_mbid);
    } else {
      const metadata: TrackMetadata = {
        additional_info: {
          release_mbid: track.release_mbid,
          recording_mbid: track.recording_mbid,
        },

        artist_name: track.artist_credit_name,
        track_name: track.recording_name,
        release_name: track.release_name,
      };
      onSelectRecording(metadata);
    }
  };

  const trimmedInputValue = inputValue.trim();
  const showNoResults =
    Boolean(noResultsQuery) && noResultsQuery === trimmedInputValue;

  useEffect(() => {
    setSearchResults([]);
    setNoResultsQuery("");
    if (!trimmedInputValue) {
      setLoading(false);
      return undefined;
    }
    setLoading(true);
    const isValidUUID = UUID_REGEXP.test(trimmedInputValue);
    const isValidRecordingUUID =
      MB_RECORDING_MBID_REGEXP.test(trimmedInputValue) ||
      LB_RECORDING_MBID_REGEXP.test(trimmedInputValue);
    const isValidAlbumUUID =
      MB_RELEASE_MBID_REGEXP.test(trimmedInputValue) ||
      LB_RELEASE_MBID_REGEXP.test(trimmedInputValue) ||
      MB_RELEASE_GROUP_MBID_REGEXP.test(trimmedInputValue) ||
      LB_ALBUM_MBID_REGEXP.test(trimmedInputValue);
    if (isValidAlbumUUID && isFunction(switchMode)) {
      switchMode(trimmedInputValue);
      return undefined;
    }
    if (isValidUUID || isValidRecordingUUID) {
      throttledHandleValidMBID(trimmedInputValue);
      return undefined;
    }
    const controller = new AbortController();
    throttledSearchTrack(trimmedInputValue, controller.signal);
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trimmedInputValue]);

  return (
    <div>
      <div className="input-group dropdown-search" ref={dropdownRef}>
        <input
          ref={inputRefLocal}
          type="search"
          value={inputValue}
          className="form-control"
          id="recording-mbid"
          name="recording-mbid"
          onChange={(event) => {
            setInputValue(event.target.value);
            onSearchTextChange?.(event.target.value);
          }}
          placeholder={placeholder}
          required={requiredInput}
        />
        <button className="btn btn-secondary" type="button" onClick={reset}>
          {loading ? (
            <FontAwesomeIcon icon={faSpinner} spin />
          ) : (
            <FontAwesomeIcon icon={faTimesCircle} />
          )}
        </button>
        {Boolean(searchResults?.length) && (
          <select
            className="dropdown-search-suggestions"
            size={Math.min(searchResults.length + 1, 8)}
            onChange={(e) => {
              if (!e.currentTarget.value) {
                // clicked on "no more options"
                return;
              }
              e.target.blur();
              const selectedTrack = searchResults.find(
                (track) => track.recording_mbid === e.target.value
              );
              selectSearchResult(selectedTrack!);
              reset();
            }}
            tabIndex={-1}
          >
            {searchResults.map((track, index) => {
              const trackNameAndArtistName = `${track.recording_name} - ${track.artist_credit_name}`;
              return (
                <option
                  key={track.recording_mbid}
                  value={track.recording_mbid}
                  style={
                    index === selectedIndex
                      ? { backgroundColor: "#353070", color: "white" }
                      : {}
                  }
                  aria-selected={index === selectedIndex}
                  title={trackNameAndArtistName}
                >
                  {trackNameAndArtistName}
                </option>
              );
            })}
            {searchResults.length < 10 && (
              <option value="" style={{ textAlign: "center", color: "gray" }}>
                — No more options —
              </option>
            )}
          </select>
        )}
      </div>
      {onManualEntry && (
        <>
          <div className={showNoResults ? "mt-2" : undefined} role="status">
            {showNoResults && "No matching recordings found."}
          </div>
          {showNoResults && (
            <button
              className="btn btn-link p-0"
              type="button"
              onClick={() => onManualEntry(noResultsQuery)}
            >
              Enter track details manually
            </button>
          )}
        </>
      )}
    </div>
  );
});

export default SearchTrackOrMBID;
