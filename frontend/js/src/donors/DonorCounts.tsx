import { faListAlt, faMusic } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import * as React from "react";
import { Link } from "react-router";
import { formatListenCount } from "../explore/fresh-releases/utils";

type DonorCountsProps = {
  username: string;
  listenCount?: number | null;
  playlistCount?: number | null;
};

/** A donor's listen and playlist counts, linking to their stats and playlists. */
function DonorCounts(props: DonorCountsProps) {
  const { username, listenCount, playlistCount } = props;

  if (!listenCount && !playlistCount) {
    return null;
  }

  const userPath = `/user/${encodeURIComponent(username)}`;

  return (
    <div className="donor-counts">
      {listenCount ? (
        <Link
          className="listen-item"
          to={`${userPath}/stats/?range=all_time`}
          title={`See ${username}'s stats`}
        >
          <FontAwesomeIcon icon={faMusic} />
          {formatListenCount(listenCount)} Listens
        </Link>
      ) : null}
      {playlistCount ? (
        <Link
          className="listen-item"
          to={`${userPath}/playlists/`}
          title={`See ${username}'s playlists`}
        >
          <FontAwesomeIcon icon={faListAlt} />
          {formatListenCount(playlistCount)} Playlists
        </Link>
      ) : null}
    </div>
  );
}

export default DonorCounts;
