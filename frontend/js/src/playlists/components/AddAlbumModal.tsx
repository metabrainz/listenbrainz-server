import * as React from "react";
import NiceModal, { bootstrapDialog, useModal } from "@ebay/nice-modal-react";
import { Modal } from "react-bootstrap";
import AddAlbumListens from "../../user/components/AddAlbumListens";

type AddAlbumModalProps = {
  // Release or release group URL, or release MBID
  initialText: string;
};

export type AddAlbumModalResult =
  | { tracks: TrackMetadata[] }
  // The user pasted a recording URL in the album search
  | { recordingURL: string };

export default NiceModal.create(({ initialText }: AddAlbumModalProps) => {
  const modal = useModal();
  const [selected, setSelected] = React.useState<Listen[]>([]);

  const close = (result?: AddAlbumModalResult) => {
    modal.resolve(result);
    modal.remove();
  };

  return (
    <Modal
      {...bootstrapDialog(modal)}
      onHide={() => close()}
      id="AddAlbumModal"
      aria-labelledby="AddAlbumModalLabel"
    >
      <Modal.Header closeButton>
        <Modal.Title id="AddAlbumModalLabel">Add album</Modal.Title>
      </Modal.Header>
      <Modal.Body>
        <AddAlbumListens
          initialText={initialText}
          onPayloadChange={setSelected}
          switchMode={(recordingURL) => close({ recordingURL })}
        />
        <small className="text-muted">
          Tracks already in the playlist will be skipped.
        </small>
      </Modal.Body>
      <Modal.Footer>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={() => close()}
        >
          Close
        </button>
        <button
          type="button"
          className="btn btn-success"
          disabled={!selected.length}
          onClick={() =>
            close({ tracks: selected.map((listen) => listen.track_metadata) })
          }
        >
          Add {selected.length} track{selected.length === 1 ? "" : "s"}
        </button>
      </Modal.Footer>
    </Modal>
  );
});
