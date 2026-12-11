import * as React from "react";
import NiceModal, { useModal, bootstrapDialog } from "@ebay/nice-modal-react";
import { Modal } from "react-bootstrap";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import { faCopy } from "@fortawesome/free-solid-svg-icons";
import hljs from "highlight.js/lib/core";
import DOMPurify from "dompurify";

const jsonLanguage = require("highlight.js/lib/languages/json");

hljs.registerLanguage("json", jsonLanguage);

export type ListenPayloadModalProps = {
  listen: Listen | JSPFPlaylist;
};

export function ListenPayloadPreview({ json }: { json: string }) {
  const highlightedBody = hljs.highlightAuto(json).value;
  return (
    <pre className="listen-payload-preview">
      <code
        className="hljs"
        // eslint-disable-next-line react/no-danger
        dangerouslySetInnerHTML={{
          __html: DOMPurify.sanitize(highlightedBody),
        }}
      />
    </pre>
  );
}

export default NiceModal.create(({ listen }: ListenPayloadModalProps) => {
  const modal = useModal();

  const stringifiedJSON = JSON.stringify(listen, null, 2);

  const copyToClipboard = async () => {
    await navigator.clipboard.writeText(stringifiedJSON);
  };

  return (
    <Modal
      {...bootstrapDialog(modal)}
      title="Inspect listen"
      aria-labelledby="ListenPayloadModalLabel"
      id="ListenPayloadModal"
    >
      <Modal.Header closeButton>
        <Modal.Title id="ListenPayloadModalLabel">Inspect listen</Modal.Title>
      </Modal.Header>
      <Modal.Body>
        <ListenPayloadPreview json={stringifiedJSON} />
      </Modal.Body>
      <Modal.Footer>
        <button
          type="button"
          className="btn btn-info"
          onClick={copyToClipboard}
        >
          <FontAwesomeIcon icon={faCopy} /> Copy
        </button>
        <button
          type="button"
          className="btn btn-secondary"
          onClick={modal.hide}
        >
          Close
        </button>
      </Modal.Footer>
    </Modal>
  );
});
