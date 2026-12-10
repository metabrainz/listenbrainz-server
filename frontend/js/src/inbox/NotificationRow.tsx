import * as React from "react";
import { Link } from "react-router";
import { Dropdown } from "react-bootstrap";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faXmark } from "@fortawesome/free-solid-svg-icons";
import type { listenbrainz } from "@metabrainz/synapse-types";
import type { NotificationView } from "./notificationViews";
import { shortTime } from "./time";

// Event links come from other users' actions, so only web links are followed;
// anything else, such as javascript: or a malformed URL, shows as no link.
// A link to this site gets the path the app can open without reloading.
function parseLink(
  href?: string
): { href: string; pathInApp?: string } | undefined {
  if (!href) return undefined;
  let url: URL;
  try {
    url = new URL(href, window.location.origin);
  } catch {
    return undefined;
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") return undefined;
  return {
    href: url.href,
    pathInApp:
      url.origin === window.location.origin
        ? url.pathname + url.search + url.hash
        : undefined,
  };
}

function Avatar({ view, cover }: { view: NotificationView; cover?: string }) {
  const [broken, setBroken] = React.useState(false);
  if (cover && !broken) {
    return (
      <span className="notification-avatar cover">
        <img
          src={cover}
          alt=""
          data-testid="notification-cover"
          onError={() => setBroken(true)}
        />
      </span>
    );
  }
  return (
    <span className={`notification-avatar ${view.feedEvent}`}>
      <FontAwesomeIcon icon={view.icon} fixedWidth />
    </span>
  );
}

type NotificationRowProps = {
  notification: listenbrainz.Notification;
  view: NotificationView;
  cover?: string;
  onOpen: (inApp: boolean) => void;
  onDismiss: () => void;
  dismissing: boolean;
};

export default function NotificationRow({
  notification,
  view,
  cover,
  onOpen,
  onDismiss,
  dismissing,
}: NotificationRowProps) {
  const link = parseLink(view.href);
  const content = (
    <>
      <Avatar view={view} cover={cover} />
      <span>{view.text}</span>
    </>
  );
  let main: React.ReactNode;
  if (link?.pathInApp) {
    main = (
      <Dropdown.Item
        as={Link}
        to={link.pathInApp}
        onClick={() => onOpen(true)}
        className="notification-main"
      >
        {content}
      </Dropdown.Item>
    );
  } else {
    main = (
      <Dropdown.Item
        // A message can hold its own links, which can't sit inside another link.
        as={link ? "a" : "div"}
        href={link?.href}
        onClick={() => onOpen(false)}
        className="notification-main"
      >
        {content}
      </Dropdown.Item>
    );
  }

  return (
    <div className={`notification-row ${notification.read_at ? "" : "unread"}`}>
      {main}
      <div className="notification-meta">
        <small
          className="text-muted"
          title={new Date(notification.created_at).toLocaleString()}
        >
          {shortTime(notification.created_at)}
        </small>
        <button
          type="button"
          className="btn btn-link btn-sm p-0 text-muted"
          aria-label="Dismiss"
          title="Dismiss"
          onClick={onDismiss}
          disabled={dismissing}
        >
          <FontAwesomeIcon icon={faXmark} />
        </button>
      </div>
    </div>
  );
}
