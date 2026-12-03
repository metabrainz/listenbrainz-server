import { faListAlt, faMusic } from "@fortawesome/free-solid-svg-icons";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import * as React from "react";
import { Link } from "react-router";
import { formatListenCount } from "../explore/fresh-releases/utils";

type DonorCountsProps = {
  username: string;
  listenCount?: number | null;
  playlistCount?: number | null;
  className: string;
  linkClassName?: string;
};

/** A donor's listen and playlist counts, linking to their stats and playlists. */
function DonorCounts(props: DonorCountsProps) {
  const {
    username,
    listenCount,
    playlistCount,
    className,
    linkClassName,
  } = props;

  if (!listenCount && !playlistCount) {
    return null;
  }

  const userPath = `/user/${encodeURIComponent(username)}`;

  return (
    <div className={className}>
      {listenCount ? (
        <Link
          className={linkClassName}
          to={`${userPath}/stats/?range=all_time`}
          title={`${listenCount.toLocaleString()} listens`}
        >
          <FontAwesomeIcon icon={faMusic} />
          {formatListenCount(listenCount)} Listens
        </Link>
      ) : null}
      {playlistCount ? (
        <Link
          className={linkClassName}
          to={`${userPath}/playlists/`}
          title={`${playlistCount.toLocaleString()} playlists`}
        >
          <FontAwesomeIcon icon={faListAlt} />
          {formatListenCount(playlistCount)} Playlists
        </Link>
      ) : null}
    </div>
  );
}

export default DonorCounts;
