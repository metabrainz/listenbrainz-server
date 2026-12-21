import * as React from "react";
import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import PlayingNowPage from "../../src/metadata-viewer/MetadataViewerPage";
import APIService from "../../src/utils/APIService";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

let mockPlayingNow: (data: string) => void;
jest.mock("socket.io-client", () => ({
  io: () => ({
    on(event: string, callback: typeof mockPlayingNow) {
      if (event === "playing_now") mockPlayingNow = callback;
    },
    close: jest.fn(),
  }),
}));

jest.mock("@fortawesome/react-fontawesome", () => ({
  FontAwesomeIcon: ({
    title,
    className,
  }: React.HTMLAttributes<HTMLSpanElement>) => (
    <span className={className}>{title}</span>
  ),
}));

jest.mock("node-vibrant/browser", () => ({
  Vibrant: { from: () => ({ getPalette: async () => undefined }) },
}));

const firstListen: Listen = {
  listened_at: 0,
  track_metadata: { track_name: "First", artist_name: "Artist" },
};
const nextListen: Listen = {
  listened_at: 0,
  track_metadata: { track_name: "Next", artist_name: "Artist" },
};

function metadata(title: string): MetadataLookup {
  return {
    recording_name: title,
    recording_mbid: `${title}-mbid`,
    artist_credit_name: "Artist",
    artist_mbids: [],
    release_name: "",
    release_mbid: "",
    metadata: {},
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

const api = new APIService("");
const lookup = jest.spyOn(api, "lookupRecordingMetadata");
const feedback = jest.spyOn(api, "getFeedbackForUserForRecordings");
const submit = jest.spyOn(api, "submitFeedback").mockResolvedValue(200);

function renderPage() {
  renderWithProviders(<PlayingNowPage playingNow={firstListen} />, {
    APIService: api,
  });
}

async function playNext() {
  await act(async () => {
    mockPlayingNow(JSON.stringify(nextListen));
  });
}

beforeEach(() => {
  lookup.mockImplementation(async (_, title) => metadata(title));
  feedback.mockResolvedValue({ feedback: [] });
});

it("keeps the latest recording and submits feedback for it when an older lookup finishes last", async () => {
  const first = deferred<MetadataLookup>();
  lookup.mockReturnValueOnce(first.promise);
  renderPage();
  await playNext();
  await act(async () => first.resolve(metadata("First")));

  expect(screen.getByRole("link", { name: "Next" })).toHaveAttribute(
    "href",
    "https://musicbrainz.org/recording/Next-mbid"
  );
  fireEvent.click(screen.getByText("Love"));
  expect(submit).toHaveBeenCalledWith(
    expect.any(String),
    1,
    undefined,
    "Next-mbid"
  );
});

it("drops the previous recording when the new lookup fails", async () => {
  renderPage();
  await screen.findByRole("link", { name: "First" });
  lookup.mockRejectedValueOnce(new Error("Lookup failed"));
  await playNext();

  expect(screen.getByTitle("Next")).toBeInTheDocument();
  fireEvent.click(screen.getByText("Love"));
  expect(submit).not.toHaveBeenCalled();
});

it("ignores late feedback for the previous recording", async () => {
  const first = deferred<{ feedback: { score: number }[] }>();
  feedback.mockReturnValueOnce(first.promise);
  renderPage();
  await screen.findByRole("link", { name: "First" });
  await playNext();
  await act(async () => first.resolve({ feedback: [{ score: 1 }] }));

  fireEvent.click(screen.getByText("Love"));
  expect(submit).toHaveBeenCalledWith(
    expect.any(String),
    1,
    undefined,
    "Next-mbid"
  );
});

it("clears the loved state when the next listen has no recording ID", async () => {
  feedback.mockResolvedValue({ feedback: [{ score: 1 }] });
  renderPage();
  await waitFor(() => expect(screen.getByText("Love")).toHaveClass("loved"));
  lookup.mockResolvedValueOnce(null);
  await playNext();

  expect(screen.getByText("Love")).not.toHaveClass("loved");
});
