import * as React from "react";
import { Link } from "react-router";
import { Dropdown } from "react-bootstrap";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faBell, faChevronRight } from "@fortawesome/free-solid-svg-icons";
import type { EventType } from "./synapseApi";
import useInbox from "./useInbox";
import useInboxLiveUpdates from "./useInboxLiveUpdates";
import useRecordingCovers from "./useRecordingCovers";
import viewNotification, { filterOptions } from "./notificationViews";
import { byDay } from "./time";
import InboxHeader from "./InboxHeader";
import InboxFilters from "./InboxFilters";
import NotificationRow from "./NotificationRow";

function describeFilter(unreadOnly: boolean, typeName?: string) {
  if (typeName) return unreadOnly ? `unread ${typeName}` : typeName;
  return unreadOnly ? "unread notifications" : undefined;
}

function emptyMessage(unreadOnly: boolean, typeName?: string) {
  if (typeName)
    return unreadOnly ? `No unread ${typeName}` : `No ${typeName} yet`;
  return unreadOnly ? "You're all caught up" : "No notifications yet";
}

export default function NotificationBell() {
  const [open, setOpen] = React.useState(false);
  const [unreadOnly, setUnreadOnly] = React.useState(false);
  const [eventType, setEventType] = React.useState<EventType>();
  const inbox = useInbox(open, { unreadOnly, eventType });
  const { list, markRead, markAllRead, dismiss, dismissAll } = inbox;
  const count = inbox.unreadCount.data;
  useInboxLiveUpdates(inbox.api, count !== undefined);

  const rows = (list.data ?? []).flatMap((notification) => {
    const view = viewNotification(notification);
    return view ? [{ notification, view }] : [];
  });
  const covers = useRecordingCovers(
    rows.flatMap(({ view }) =>
      !view.cover && view.recordingMbid ? [view.recordingMbid] : []
    )
  );

  // Hidden until the inbox has been read once: no Synapse, or no access to it.
  if (count === undefined) {
    return null;
  }

  const mutations = [markRead, markAllRead, dismiss, dismissAll];
  const onToggle = (show: boolean) => {
    setOpen(show);
    if (show) mutations.forEach((m) => m.reset());
  };

  const typeName = filterOptions.find((o) => o.type === eventType)?.name;
  const filteredTo = describeFilter(unreadOnly, typeName);
  let status: React.ReactNode = null;
  if (list.isError) {
    status = (
      <Dropdown.ItemText className="text-danger">
        Couldn&apos;t load notifications, try again later.
      </Dropdown.ItemText>
    );
  } else if (mutations.some((m) => m.isError)) {
    status = (
      <Dropdown.ItemText className="text-danger">
        Couldn&apos;t update notifications, try again later.
      </Dropdown.ItemText>
    );
  } else if (list.isPending) {
    status = (
      <Dropdown.ItemText className="text-muted">Loading…</Dropdown.ItemText>
    );
  } else if (rows.length === 0) {
    status = (
      <Dropdown.ItemText className="text-muted">
        {emptyMessage(unreadOnly, typeName)}
      </Dropdown.ItemText>
    );
  }

  return (
    <Dropdown
      show={open}
      onToggle={onToggle}
      align="end"
      // The filters live inside the menu, so only a click outside closes it.
      autoClose="outside"
      className="notification-bell"
    >
      <Dropdown.Toggle
        variant="link"
        aria-label={`Notifications, ${count} unread`}
        title="Notifications"
      >
        <FontAwesomeIcon icon={faBell} fixedWidth />
        {count > 0 && (
          <span className="badge rounded-pill">
            {count > 99 ? "99+" : count}
          </span>
        )}
      </Dropdown.Toggle>
      <Dropdown.Menu className="notification-menu p-0">
        <InboxHeader
          key={String(open)}
          unreadCount={count}
          canClear={rows.length > 0 || filteredTo !== undefined}
          filteredTo={filteredTo}
          onMarkAllRead={() => markAllRead.mutate()}
          markingAllRead={markAllRead.isPending}
          onClearAll={() => dismissAll.mutate()}
          clearing={dismissAll.isPending}
        />
        <InboxFilters
          unreadCount={count}
          unreadOnly={unreadOnly}
          onUnreadOnlyChange={setUnreadOnly}
          eventType={eventType}
          onEventTypeChange={setEventType}
        />
        <div className="notification-list">
          {status}
          {byDay(rows, ({ notification }) => notification.created_at).map(
            (section) => (
              <React.Fragment key={section.title}>
                <Dropdown.Header>{section.title}</Dropdown.Header>
                {section.items.map(({ notification, view }) => (
                  <NotificationRow
                    key={notification.id}
                    notification={notification}
                    view={view}
                    cover={
                      view.cover ??
                      (view.recordingMbid && covers[view.recordingMbid]) ??
                      undefined
                    }
                    onOpen={(inApp) => {
                      if (!notification.read_at)
                        markRead.mutate(notification.id);
                      if (inApp) setOpen(false);
                    }}
                    onDismiss={() => dismiss.mutate(notification.id)}
                    dismissing={
                      dismiss.isPending && dismiss.variables === notification.id
                    }
                  />
                ))}
              </React.Fragment>
            )
          )}
        </div>
        <Dropdown.Item
          as={Link}
          to="/feed/"
          onClick={() => setOpen(false)}
          className="notification-foot"
        >
          See all in Feed <FontAwesomeIcon icon={faChevronRight} size="xs" />
        </Dropdown.Item>
      </Dropdown.Menu>
    </Dropdown>
  );
}
