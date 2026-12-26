import * as React from "react";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faCheckDouble, faTrashCan } from "@fortawesome/free-solid-svg-icons";

type InboxHeaderProps = {
  unreadCount: number;
  canClear: boolean;
  filteredTo?: string;
  onMarkAllRead: () => void;
  markingAllRead: boolean;
  onClearAll: () => void;
  clearing: boolean;
};

// The actions act on the whole inbox, whatever the filters show, so clearing
// asks first and says so when a filter is on.
export default function InboxHeader({
  unreadCount,
  canClear,
  filteredTo,
  onMarkAllRead,
  markingAllRead,
  onClearAll,
  clearing,
}: InboxHeaderProps) {
  const [confirming, setConfirming] = React.useState(false);

  return (
    <div className="notification-head">
      <h2>Notifications</h2>
      {!confirming && (
        <div className="d-flex align-items-center gap-2">
          <button
            type="button"
            className="btn btn-sm btn-link notification-action"
            aria-label="Mark all read"
            title="Mark all read"
            onClick={onMarkAllRead}
            disabled={unreadCount === 0 || markingAllRead}
          >
            <FontAwesomeIcon icon={faCheckDouble} />
          </button>
          <button
            type="button"
            className="btn btn-sm btn-link notification-action text-danger d-inline-flex align-items-center gap-1"
            onClick={() => setConfirming(true)}
            disabled={!canClear || clearing}
          >
            <FontAwesomeIcon icon={faTrashCan} />
            Clear all
          </button>
        </div>
      )}
      {confirming && (
        <div className="notification-confirm" role="alert">
          <span>
            {filteredTo
              ? `Clear all notifications, not only ${filteredTo}?`
              : "Clear all notifications?"}{" "}
            This can&apos;t be undone.
          </span>
          <div className="d-flex gap-2">
            <button
              type="button"
              className="btn btn-sm btn-danger"
              onClick={() => {
                onClearAll();
                setConfirming(false);
              }}
            >
              Clear
            </button>
            <button
              type="button"
              className="btn btn-sm btn-link"
              onClick={() => setConfirming(false)}
            >
              Cancel
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
