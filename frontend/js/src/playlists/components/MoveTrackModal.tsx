import * as React from "react";
import NiceModal, { bootstrapDialog, useModal } from "@ebay/nice-modal-react";
import { Modal } from "react-bootstrap";

type MoveTrackModalProps = {
  trackName: string;
  currentPosition: number;
  trackCount: number;
};

export default NiceModal.create((props: MoveTrackModalProps) => {
  const modal = useModal();
  const { trackName, currentPosition, trackCount } = props;
  const [position, setPosition] = React.useState(String(currentPosition));

  const positionNumber = Number(position);
  const isValid =
    Number.isInteger(positionNumber) &&
    positionNumber >= 1 &&
    positionNumber <= trackCount;

  const move = (event?: React.FormEvent) => {
    event?.preventDefault();
    if (!isValid) {
      return;
    }
    modal.resolve(positionNumber);
    modal.remove();
  };

  const cancel = () => {
    modal.resolve(undefined);
    modal.remove();
  };

  return (
    <Modal
      {...bootstrapDialog(modal)}
      onHide={cancel}
      title="Move track"
      aria-labelledby="MoveTrackModalLabel"
      id="MoveTrackModal"
    >
      <form onSubmit={move}>
        <Modal.Header closeButton>
          <Modal.Title id="MoveTrackModalLabel">Move track</Modal.Title>
        </Modal.Header>
        <Modal.Body>
          <label htmlFor="move-track-position" className="form-label">
            Move <b>{trackName}</b> to position (1 to {trackCount})
          </label>
          <input
            id="move-track-position"
            type="number"
            className="form-control"
            min={1}
            max={trackCount}
            step={1}
            value={position}
            onChange={(event) => setPosition(event.target.value)}
          />
        </Modal.Body>
        <Modal.Footer>
          <button type="button" className="btn btn-secondary" onClick={cancel}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={!isValid}>
            Move
          </button>
        </Modal.Footer>
      </form>
    </Modal>
  );
});
