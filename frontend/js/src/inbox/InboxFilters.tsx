import * as React from "react";
import type { EventType } from "./synapseApi";
import { filterOptions } from "./notificationViews";

type InboxFiltersProps = {
  unreadCount: number;
  unreadOnly: boolean;
  onUnreadOnlyChange: (unreadOnly: boolean) => void;
  eventType?: EventType;
  onEventTypeChange: (eventType?: EventType) => void;
};

export default function InboxFilters({
  unreadCount,
  unreadOnly,
  onUnreadOnlyChange,
  eventType,
  onEventTypeChange,
}: InboxFiltersProps) {
  const tab = (label: React.ReactNode, selected: boolean, value: boolean) => (
    <button
      type="button"
      className={`notification-chip ${selected ? "active" : ""}`}
      aria-pressed={selected}
      onClick={() => onUnreadOnlyChange(value)}
    >
      {label}
    </button>
  );

  return (
    <div className="notification-filters">
      <div className="d-flex">
        {tab("All", !unreadOnly, false)}
        {tab(<>Unread {unreadCount > 0 && unreadCount}</>, unreadOnly, true)}
      </div>
      <select
        className="form-select form-select-sm w-auto"
        aria-label="Filter by type"
        value={eventType ?? ""}
        onChange={(e) =>
          onEventTypeChange(
            filterOptions.find((o) => o.type === e.target.value)?.type
          )
        }
      >
        <option value="">All types</option>
        {filterOptions.map((o) => (
          <option key={o.type} value={o.type}>
            {o.label}
          </option>
        ))}
      </select>
    </div>
  );
}
