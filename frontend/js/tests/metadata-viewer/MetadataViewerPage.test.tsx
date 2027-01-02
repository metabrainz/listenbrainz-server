import * as React from "react";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import PlayingNowPage from "../../src/metadata-viewer/MetadataViewerPage";
import getPlayingNowRoutes from "../../src/player/routes/listening-now-routes";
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
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((done, fail) => {
    resolve = done;
    reject = fail;
  });
  return { promise, resolve, reject };
}

const api = new APIService("");
const lookup = jest.spyOn(api, "lookupRecordingMetadata");
const feedback = jest.spyOn(api, "getFeedbackForUserForRecordings");
const submit = jest.spyOn(api, "submitFeedback").mockResolvedValue(200);

function renderPage() {
  return renderWithProviders(<PlayingNowPage playingNow={firstListen} />, {
    APIService: api,
  });
}

async function playNext() {
  await act(async () => {
    mockPlayingNow(JSON.stringify(nextListen));
  });
}

async function expectLoveForNextRecording() {
  expect(screen.getByRole("link", { name: "Next" })).toHaveAttribute(
    "href",
    "https://musicbrainz.org/recording/Next-mbid"
  );
  await userEvent.click(screen.getByText("Love"));
  expect(submit).toHaveBeenCalledWith(
    expect.any(String),
    1,
    undefined,
    "Next-mbid"
  );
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

  await expectLoveForNextRecording();
});

it("drops the previous recording when the new lookup fails", async () => {
  renderPage();
  await screen.findByRole("link", { name: "First" });
  lookup.mockRejectedValueOnce(new Error("Lookup failed"));
  await playNext();

  expect(screen.getByTitle("Next")).toBeInTheDocument();
  await userEvent.click(screen.getByText("Love"));
  expect(submit).not.toHaveBeenCalled();
});

it("retries a failed lookup on a fresh copy of the same listen only until it succeeds", async () => {
  const { rerender } = renderPage();
  await screen.findByRole("link", { name: "First" });
  lookup.mockRejectedValueOnce(new Error("Lookup failed"));
  await playNext();
  expect(lookup).toHaveBeenCalledTimes(2);

  const refresh = () =>
    rerender(
      <PlayingNowPage
        playingNow={{ ...nextListen, playing_now: true }}
        requestedAt={performance.now()}
      />
    );
  refresh();
  await screen.findByRole("link", { name: "Next" });
  await expectLoveForNextRecording();

  refresh();
  expect(lookup).toHaveBeenCalledTimes(3);
  expect(screen.getByText("Love")).toHaveClass("loved");
});

it("ignores late feedback for the previous recording", async () => {
  const first = deferred<{ feedback: { score: number }[] }>();
  feedback.mockReturnValueOnce(first.promise);
  renderPage();
  await screen.findByRole("link", { name: "First" });
  await playNext();
  await act(async () => first.resolve({ feedback: [{ score: 1 }] }));

  await userEvent.click(screen.getByText("Love"));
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

it("keeps the live recording when the loader returns another copy of the initial listen", async () => {
  const { rerender } = renderPage();
  await playNext();
  rerender(<PlayingNowPage playingNow={{ ...firstListen }} />);

  await expectLoveForNextRecording();
});

it("accepts a refresh started after a live update but ignores one already in flight", async () => {
  const delayed = deferred<Response>();
  const fetch = jest
    .spyOn(window, "fetch")
    .mockResolvedValueOnce(Response.json({ playingNow: firstListen }))
    .mockReturnValueOnce(delayed.promise)
    .mockResolvedValueOnce(Response.json({ playingNow: firstListen }));
  const routes = getPlayingNowRoutes();
  routes[0].hydrateFallbackElement = <div />;
  const router = createMemoryRouter(routes, {
    initialEntries: ["/listening-now/"],
  });
  try {
    renderWithProviders(
      <RouterProvider router={router} />,
      { APIService: api },
      undefined,
      false
    );
    await screen.findByRole("link", { name: "First" });
    let refresh!: Promise<void>;
    await act(async () => {
      refresh = router.revalidate();
    });
    await waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    await playNext();
    await act(async () => {
      delayed.resolve(Response.json({ playingNow: firstListen }));
      await refresh;
    });
    expect(screen.getByRole("link", { name: "Next" })).toBeInTheDocument();

    // The same track can genuinely play again without a socket notification.
    await act(async () => router.revalidate());
    expect(screen.getByRole("link", { name: "First" })).toBeInTheDocument();
    await userEvent.click(screen.getByText("Love"));
    expect(submit).toHaveBeenCalledWith(
      expect.any(String),
      1,
      undefined,
      "First-mbid"
    );
  } finally {
    router.dispose();
    fetch.mockRestore();
  }
});

it("restores neutral feedback when both Love and Hate fail", async () => {
  const love = deferred<number>();
  const hate = deferred<number>();
  submit.mockReturnValueOnce(love.promise).mockReturnValueOnce(hate.promise);
  renderPage();
  await screen.findByRole("link", { name: "First" });

  await userEvent.click(screen.getByText("Love"));
  await userEvent.click(screen.getByText("Hate"));
  const logError = jest.spyOn(console, "error").mockImplementation(() => {});
  try {
    await act(async () => love.reject(new Error("Love failed")));
    expect(screen.getByText("Hate")).toHaveClass("hated");
    await act(async () => hate.reject(new Error("Hate failed")));
    expect(logError).toHaveBeenCalledTimes(2);
  } finally {
    logError.mockRestore();
  }

  expect(screen.getByText("Love")).not.toHaveClass("loved");
  expect(screen.getByText("Hate")).not.toHaveClass("hated");
});

it("keeps the latest saved score when the earlier submission finishes last", async () => {
  const love = deferred<number>();
  submit.mockReturnValueOnce(love.promise);
  renderPage();
  await screen.findByRole("link", { name: "First" });

  await userEvent.click(screen.getByText("Love"));
  await userEvent.click(screen.getByText("Hate"));
  await act(async () => love.resolve(200));

  expect(screen.getByText("Hate")).toHaveClass("hated");
});
