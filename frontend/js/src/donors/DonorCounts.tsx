import { faListAlt, faMusic } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import * as React from "react";
import { Link } from "react-router";
import { formatListenCount } from "../explore/fresh-releases/utils";

type DonorCountsProps = {
  username: string;
  listenCount?: number | null;
  playlistCount?: number | null;
  className?: string;
};

/**
 * A donor's listen and playlist counts, linking to their stats and playlists.
 *
 * Uses the site-wide pill style so the counts look the same on the donors page
 * and in the Recent Donors widget, and follow the theme with the other pills.
 */
function DonorCounts(props: DonorCountsProps) {
  const { username, listenCount, playlistCount, className } = props;

  if (!listenCount && !playlistCount) {
    return null;
  }

  const userPath = `/user/${encodeURIComponent(username)}`;

  return (
    <div className={`d-flex flex-wrap gap-1 ${className ?? ""}`.trim()}>
      {listenCount ? (
        <Link
          className="pill"
          to={`${userPath}/stats/?range=all_time`}
          title={`See ${username}'s stats`}
        >
          <FontAwesomeIcon icon={faMusic} className="me-1" fixedWidth />
          {formatListenCount(listenCount)} Listens
        </Link>
      ) : null}
      {playlistCount ? (
        <Link
          className="pill"
          to={`${userPath}/playlists/`}
          title={`See ${username}'s playlists`}
        >
          <FontAwesomeIcon icon={faListAlt} className="me-1" fixedWidth />
          {formatListenCount(playlistCount)} Playlists
        </Link>
      ) : null}
    </div>
  );
}

export default DonorCounts;
