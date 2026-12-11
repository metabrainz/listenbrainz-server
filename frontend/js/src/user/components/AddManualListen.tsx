import React, { useEffect, useMemo, useRef, useState } from "react";
import { Button, Dropdown, Form, InputGroup } from "react-bootstrap";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faChevronCircleRight,
  faXmark,
} from "@fortawesome/free-solid-svg-icons";
import { ListenPayloadPreview } from "../../common/listens/ListenPayloadModal";

// The listen submission API accepts durations of up to 24 days.
const MAX_DURATION_SECONDS = 24 * 24 * 60 * 60;

const OPTIONAL_FIELDS = [
  { name: "album", label: "Album" },
  { name: "trackNumber", label: "Track number" },
  { name: "duration", label: "Duration (seconds)" },
  { name: "sourceUrl", label: "Source URL" },
] as const;

type OptionalField = typeof OPTIONAL_FIELDS[number]["name"];
type OptionalValues = Partial<Record<OptionalField, string>>;

function isWebUrl(url: string) {
  try {
    return Boolean(new URL(url).hostname) && /^https?:\/\//i.test(url);
  } catch {
    return false;
  }
}

type AddManualListenProps = {
  initialTitle: string;
  onPayloadChange: (listens: Listen[]) => void;
};

export default function AddManualListen({
  initialTitle,
  onPayloadChange,
}: AddManualListenProps) {
  const [title, setTitle] = useState(initialTitle);
  const [artist, setArtist] = useState("");
  const [optionalValues, setOptionalValues] = useState<OptionalValues>({});
  const [showFieldPicker, setShowFieldPicker] = useState(false);
  const [showPreview, setShowPreview] = useState(false);
  const titleInput = useRef<HTMLInputElement>(null);
  const addFieldButton = useRef<HTMLButtonElement>(null);
  const optionalInputs = useRef<
    Partial<Record<OptionalField, HTMLInputElement | null>>
  >({});
  const nextFocus = useRef<OptionalField | "picker">();

  useEffect(() => {
    titleInput.current?.focus();
  }, []);

  useEffect(() => {
    if (nextFocus.current === "picker") {
      addFieldButton.current?.focus();
    } else if (nextFocus.current) {
      optionalInputs.current[nextFocus.current]?.focus();
    }
    nextFocus.current = undefined;
  }, [optionalValues]);

  const availableFields = OPTIONAL_FIELDS.filter(
    ({ name }) => optionalValues[name] === undefined
  );
  const selectedFields = OPTIONAL_FIELDS.filter(
    ({ name }) => optionalValues[name] !== undefined
  );

  const addField = (name: OptionalField) => {
    nextFocus.current = name;
    setOptionalValues((values) => ({ ...values, [name]: "" }));
  };

  const removeField = (name: OptionalField) => {
    nextFocus.current = "picker";
    setOptionalValues((values) => {
      const remainingValues = { ...values };
      delete remainingValues[name];
      return remainingValues;
    });
  };

  const album = optionalValues.album?.trim();
  const trackNumber = optionalValues.trackNumber?.trim();
  const duration = optionalValues.duration?.trim() ?? "";
  const url = optionalValues.sourceUrl?.trim();
  const durationSeconds = Number(duration);
  const invalidDuration =
    Boolean(duration) &&
    (!/^\d+$/.test(duration) ||
      durationSeconds < 1 ||
      durationSeconds > MAX_DURATION_SECONDS);
  const invalidUrl = Boolean(url && !isWebUrl(url));
  const fieldErrors: OptionalValues = {
    duration: invalidDuration
      ? "Enter a whole number of seconds from 1 to 2,073,600."
      : undefined,
    sourceUrl: invalidUrl
      ? "Enter a URL starting with http:// or https://."
      : undefined,
  };

  const metadata = useMemo<TrackMetadata | undefined>(() => {
    if (!title.trim() || !artist.trim() || invalidDuration || invalidUrl) {
      return undefined;
    }
    return {
      track_name: title.trim(),
      artist_name: artist.trim(),
      ...(album && { release_name: album }),
      additional_info: {
        submission_client: "listenbrainz web",
        ...(trackNumber && { tracknumber: trackNumber }),
        ...(durationSeconds && { duration: durationSeconds }),
        ...(url && { origin_url: url }),
      },
    };
  }, [
    title,
    artist,
    album,
    trackNumber,
    durationSeconds,
    url,
    invalidDuration,
    invalidUrl,
  ]);

  useEffect(() => {
    onPayloadChange(
      metadata ? [{ listened_at: 0, track_metadata: metadata }] : []
    );
  }, [metadata, onPayloadChange]);

  return (
    <>
      <div className="row g-3">
        <Form.Group className="col-sm-6" controlId="manual-listen-title">
          <Form.Label>Track title</Form.Label>
          <Form.Control
            ref={titleInput}
            type="text"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            required
          />
        </Form.Group>
        <Form.Group className="col-sm-6" controlId="manual-listen-artist">
          <Form.Label>Artist</Form.Label>
          <Form.Control
            type="text"
            value={artist}
            onChange={(event) => setArtist(event.target.value)}
            required
          />
        </Form.Group>
      </div>
      <div className="border-top pt-3 mt-3">
        {selectedFields.length > 0 && (
          <div className="row g-3 mb-3">
            {selectedFields.map(({ name, label }) => {
              const fieldId = `manual-listen-${name}`;
              const error = fieldErrors[name];
              return (
                <Form.Group key={name} className="col-sm-6" controlId={fieldId}>
                  <Form.Label>{label}</Form.Label>
                  <InputGroup hasValidation>
                    <Form.Control
                      ref={(input) => {
                        optionalInputs.current[name] = input;
                      }}
                      type={name === "sourceUrl" ? "url" : "text"}
                      inputMode={name === "duration" ? "numeric" : undefined}
                      value={optionalValues[name]}
                      onChange={(event) => {
                        const { value } = event.target;
                        setOptionalValues((values) => ({
                          ...values,
                          [name]: value,
                        }));
                      }}
                      isInvalid={Boolean(error)}
                      aria-invalid={error ? true : undefined}
                      aria-describedby={error ? `${fieldId}-error` : undefined}
                    />
                    <Button
                      type="button"
                      variant="secondary"
                      onClick={() => removeField(name)}
                      aria-label={`Remove ${label}`}
                      title={`Remove ${label}`}
                    >
                      <FontAwesomeIcon icon={faXmark} />
                    </Button>
                    {error && (
                      <Form.Control.Feedback
                        type="invalid"
                        id={`${fieldId}-error`}
                      >
                        {error}
                      </Form.Control.Feedback>
                    )}
                  </InputGroup>
                </Form.Group>
              );
            })}
          </div>
        )}
        <Dropdown
          show={showFieldPicker}
          onToggle={setShowFieldPicker}
          focusFirstItemOnShow="keyboard"
          onKeyDown={(event) => {
            if (event.key === "Escape" && showFieldPicker) {
              event.preventDefault();
              event.stopPropagation();
              setShowFieldPicker(false);
              addFieldButton.current?.focus();
            }
          }}
        >
          <Dropdown.Toggle
            variant="outline-secondary"
            id="manual-listen-field-picker"
            ref={addFieldButton}
            disabled={availableFields.length === 0}
            aria-haspopup="menu"
          >
            Add optional field
          </Dropdown.Toggle>
          <Dropdown.Menu role="menu">
            {availableFields.map(({ name, label }) => (
              <Dropdown.Item
                as="button"
                type="button"
                role="menuitem"
                key={name}
                onClick={() => addField(name)}
              >
                {label}
              </Dropdown.Item>
            ))}
          </Dropdown.Menu>
        </Dropdown>
      </div>
      {metadata && (
        <details
          className="manual-listen-details mt-3"
          onToggle={(event) => setShowPreview(event.currentTarget.open)}
        >
          <summary>
            <FontAwesomeIcon
              icon={faChevronCircleRight}
              size="sm"
              className="summary-indicator"
            />
            Preview metadata
          </summary>
          {showPreview && (
            <div className="mt-2">
              <ListenPayloadPreview json={JSON.stringify(metadata, null, 2)} />
            </div>
          )}
        </details>
      )}
    </>
  );
}
