import * as React from "react";
import { get as _get, isFunction, isUndefined } from "lodash";
import {
  faArrowsUpDown,
  faGripLines,
  faMinusCircle,
} from "@fortawesome/free-solid-svg-icons";
import { IconProp } from "@fortawesome/fontawesome-svg-core";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";

import { JSPFTrackToListen } from "../utils";
import ListenCard from "../../common/listens/ListenCard";
import ListenControl from "../../common/listens/ListenControl";

export type PlaylistItemCardProps = {
  track: JSPFTrack;
  canEdit: Boolean;
  dragEnabled?: boolean;
  removeTrackFromPlaylist?: (track: JSPFTrack) => void;
  moveTrackToPosition?: (track: JSPFTrack) => void;
  showTimestamp?: boolean;
  showUsername?: boolean;
};

export default class PlaylistItemCard extends React.Component<
  PlaylistItemCardProps
> {
  removeTrack = () => {
    const { track, removeTrackFromPlaylist } = this.props;
    if (removeTrackFromPlaylist) {
      removeTrackFromPlaylist(track);
    }
  };

  moveTrack = () => {
    const { track, moveTrackToPosition } = this.props;
    if (moveTrackToPosition) {
      moveTrackToPosition(track);
    }
  };

  render() {
    const {
      track,
      canEdit,
      dragEnabled,
      showUsername,
      showTimestamp,
      removeTrackFromPlaylist,
      moveTrackToPosition,
    } = this.props;
    // const customFields = getTrackExtension(track);
    // const trackDuration = track.duration
    //   ? millisecondsToStr(track.duration)
    //   : null;

    const isDragEnabled = dragEnabled ?? true;
    const dragHandle = canEdit ? (
      <div
        className={`drag-handle text-muted ${isDragEnabled ? "" : "disabled"}`}
        aria-disabled={!isDragEnabled}
        title={
          isDragEnabled
            ? "Drag to reorder"
            : "Switch to Default order to reorder tracks"
        }
      >
        <FontAwesomeIcon icon={faGripLines as IconProp} />
      </div>
    ) : undefined;
    const additionalMenuItems = [];
    if (canEdit && isDragEnabled && isFunction(moveTrackToPosition)) {
      additionalMenuItems.push(
        <ListenControl
          key="move-to-position"
          title="Move to position"
          text="Move to position"
          icon={faArrowsUpDown}
          action={this.moveTrack}
        />
      );
    }
    if (canEdit && isFunction(removeTrackFromPlaylist)) {
      additionalMenuItems.push(
        <ListenControl
          key="remove-from-playlist"
          title="Remove from playlist"
          text="Remove from playlist"
          icon={faMinusCircle}
          action={this.removeTrack}
        />
      );
    }
    const listen = JSPFTrackToListen(track);
    return (
      <ListenCard
        className="playlist-item-card"
        listen={listen}
        showTimestamp={showTimestamp ?? Boolean(listen.listened_at_iso)}
        showUsername={showUsername ?? Boolean(listen.user_name)}
        beforeThumbnailContent={dragHandle}
        data-recording-mbid={track.id}
        additionalMenuItems={additionalMenuItems}
      />
    );
  }
}
