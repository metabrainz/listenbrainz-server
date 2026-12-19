import * as React from "react";
import DOMPurify from "dompurify";
import type { IconDefinition } from "@fortawesome/fontawesome-svg-core";
import type { listenbrainz } from "@metabrainz/synapse-types";
import { EventType as FeedEventType } from "../user-feed/types";
import getEventTypeIcon from "../user-feed/eventTypeIcon";
import type { EventType } from "./synapseApi";

type Events = listenbrainz.ListenbrainzEvents;

export type NotificationView = {
  feedEvent: FeedEventType;
  icon: IconDefinition;
  text: React.ReactNode;
  href?: string;
  cover?: string;
  // Lets the bell look the cover up when the event was sent without one.
  recordingMbid?: string;
};

type Entry<P> = {
  feedEvent: FeedEventType;
  // In the type filter, e.g. "Follows".
  label: string;
  // In sentences, e.g. "No unread follows".
  name: string;
  view: (
    payload: P
  ) => Pick<NotificationView, "text" | "href" | "cover" | "recordingMbid">;
};

const fromRecording = (
  recording: listenbrainz.ListenedRecording,
  actor: listenbrainz.Actor
) => ({
  href: recording.url ?? actor.url,
  cover: recording.album_art_url,
  recordingMbid: recording.mbid,
});

type Reviewed = listenbrainz.Entity;

// Keyed by type so a type Synapse adds fails the type-check until it is described here.
const reviewedNouns: { [T in Reviewed["type"]]: string } = {
  recording: "the track",
  release_group: "the album",
  release: "the release",
  artist: "the artist",
};

function describeReviewed(entity: Reviewed) {
  const by = "artist_name" in entity ? entity.artist_name : undefined;
  return (
    <>
      {reviewedNouns[entity.type]} <strong>{entity.name}</strong>
      {by && <> by {by}</>}
    </>
  );
}

const reviewedCover = (entity: Reviewed) => ({
  cover: "album_art_url" in entity ? entity.album_art_url : undefined,
  recordingMbid: entity.type === "recording" ? entity.mbid : undefined,
});

// One entry per Synapse event type, so a new type fails the type-check until
// it has one here. null means the bell never shows that type.
const entries: { [K in EventType]: Entry<Events[K]> | null } = {
  follow: {
    feedEvent: FeedEventType.FOLLOW,
    label: "Follows",
    name: "follows",
    view: ({ actor }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> started following you
        </>
      ),
      href: actor.url,
    }),
  },
  notification: {
    feedEvent: FeedEventType.NOTIFICATION,
    label: "Announcements",
    name: "announcements",
    view: ({ actor, message }) => ({
      text: (
        <>
          <strong>{actor.username}</strong>:{" "}
          <span
            // Notifications come from approved senders and may contain links.
            // eslint-disable-next-line react/no-danger
            dangerouslySetInnerHTML={{ __html: DOMPurify.sanitize(message) }}
          />
        </>
      ),
    }),
  },
  cb_review: {
    feedEvent: FeedEventType.REVIEW,
    label: "Reviews",
    name: "reviews",
    view: ({ actor, entity, review }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> reviewed {describeReviewed(entity)}
        </>
      ),
      href: `https://critiquebrainz.org/review/${review.id}`,
      ...reviewedCover(entity),
    }),
  },
  recording_pin: {
    feedEvent: FeedEventType.RECORDING_PIN,
    label: "Pins",
    name: "pins",
    view: ({ actor, recording }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> pinned{" "}
          <strong>{recording.name}</strong> by {recording.artist_name}
        </>
      ),
      ...fromRecording(recording, actor),
    }),
  },
  recording_recommendation: {
    feedEvent: FeedEventType.RECORDING_RECOMMENDATION,
    label: "Recommendations",
    name: "recommendations",
    view: ({ actor, recording }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> recommended{" "}
          <strong>{recording.name}</strong> by {recording.artist_name}
        </>
      ),
      ...fromRecording(recording, actor),
    }),
  },
  personal_recording_recommendation: {
    feedEvent: FeedEventType.PERSONAL_RECORDING_RECOMMENDATION,
    label: "Sent to you",
    name: "tracks sent to you",
    view: ({ actor, recording, message }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> sent you{" "}
          <strong>{recording.name}</strong>
          {message && `: “${message}”`}
        </>
      ),
      ...fromRecording(recording, actor),
    }),
  },
  thanks: {
    feedEvent: FeedEventType.THANKS,
    label: "Thanks",
    name: "thanks",
    view: ({ actor, recording }) => ({
      text: (
        <>
          <strong>{actor.username}</strong> thanked you for{" "}
          <strong>{recording.name}</strong>
        </>
      ),
      ...fromRecording(recording, actor),
    }),
  },
  // One per listen per follower would flood the inbox; Synapse never sends these.
  listen: null,
};

export const filterOptions = (Object.keys(entries) as EventType[]).flatMap(
  (type) => {
    const entry = entries[type];
    return entry ? [{ type, label: entry.label, name: entry.name }] : [];
  }
);

// Includes types newer than this page.
export default function viewNotification<K extends EventType>(
  n: listenbrainz.Notification<K>
): NotificationView | null {
  const entry = entries[n.event_type];
  return entry
    ? {
        feedEvent: entry.feedEvent,
        icon: getEventTypeIcon(entry.feedEvent),
        ...entry.view(n.payload),
      }
    : null;
}
