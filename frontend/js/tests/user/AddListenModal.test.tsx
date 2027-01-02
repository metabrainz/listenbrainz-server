import React from "react";
import NiceModal from "@ebay/nice-modal-react";
import { act, fireEvent, screen } from "@testing-library/react";
import { toast } from "react-toastify";

import AddListenModal from "../../src/user/components/AddListenModal";
import APIService from "../../src/utils/APIService";
import { renderWithProviders } from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper } from "../test-react-query";

const apiService = new APIService("");

function openModal(now: Date) {
  jest.useFakeTimers();
  jest.setSystemTime(now);
  jest.spyOn(navigator, "languages", "get").mockReturnValue(["en-US"]);
  jest.spyOn(window, "matchMedia").mockImplementation((query) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: jest.fn(),
    removeListener: jest.fn(),
    addEventListener: jest.fn(),
    removeEventListener: jest.fn(),
    dispatchEvent: jest.fn(),
  }));
  renderWithProviders(
    <NiceModal.Provider />,
    {
      APIService: apiService,
      currentUser: { name: "tester", auth_token: "test-token" },
      userPreferences: { saveData: true },
    },
    { wrapper: ReactQueryWrapper }
  );
  act(() => {
    void NiceModal.show(AddListenModal);
  });
  return screen.getByRole("dialog");
}

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

function enterManualTrack() {
  fireEvent.click(screen.getByRole("button", { name: "Manual entry" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Track title" }), {
    target: { value: "Test track" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "Artist" }), {
    target: { value: "Test artist" },
  });
}

function addOptionalField(label: string) {
  fireEvent.click(screen.getByRole("button", { name: "Add optional field" }));
  fireEvent.click(screen.getByRole("menuitem", { name: label }));
  return screen.getByRole("textbox", { name: label });
}

function submitForm() {
  fireEvent.submit(
    screen.getByRole("button", { name: "Submit 1 listen" }).closest("form")!
  );
}

it.each([2, 14])(
  "submits hour 12 for a same-day listen at %i:30",
  async (hour) => {
    const dialog = openModal(new Date(2026, 11, 7, hour, 30));
    const submitListen = jest
      .spyOn(apiService, "submitListens")
      .mockResolvedValue(new Response(null, { status: 200 }));
    const hourInput = dialog.querySelector<HTMLInputElement>(
      'input[name="hour12"]'
    )!;
    const minuteInput = dialog.querySelector<HTMLInputElement>(
      'input[name="minute"]'
    )!;

    enterManualTrack();
    fireEvent.change(hourInput, { target: { value: "12" } });
    fireEvent.change(minuteInput, { target: { value: "0" } });
    expect(hourInput).toBeValid();
    await act(async () => submitForm());

    const expectedDate = new Date(2026, 11, 7, hour >= 12 ? 12 : 0);
    expect(submitListen).toHaveBeenCalledWith("test-token", "single", [
      {
        listened_at: expectedDate.getTime() / 1000,
        track_metadata: {
          track_name: "Test track",
          artist_name: "Test artist",
          additional_info: { submission_client: "listenbrainz web" },
        },
      },
    ]);
  }
);

it("shows a validation error before submitting a future timestamp", () => {
  const dialog = openModal(new Date(2026, 11, 7, 14, 30));
  const submitListen = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));
  const showError = jest.spyOn(toast, "error");

  enterManualTrack();
  const timestamp = dialog.querySelector<HTMLInputElement>(
    'input[type="datetime-local"]'
  )!;
  fireEvent.change(timestamp, { target: { value: "2026-12-07T15:00" } });
  submitForm();

  expect(showError).toHaveBeenCalledTimes(1);
  expect(submitListen).not.toHaveBeenCalled();
});

it("opens the separate manual entry form with the unmatched title", async () => {
  const now = new Date(2026, 11, 7, 14, 30);
  openModal(now);
  jest.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify([]), {
      headers: { "Content-Type": "application/json" },
    })
  );
  const search = screen.getByRole("searchbox");

  expect(
    screen.queryByRole("button", { name: "Enter track details manually" })
  ).not.toBeInTheDocument();
  fireEvent.change(search, { target: { value: "  Unlisted track  " } });
  expect(screen.queryByText("No matching recordings found.")).toBeNull();
  await act(async () => {
    await jest.advanceTimersByTimeAsync(1500);
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "No matching recordings found."
  );
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();

  fireEvent.click(
    screen.getByRole("button", { name: "Enter track details manually" })
  );
  expect(screen.getByRole("button", { name: "Manual entry" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  const title = screen.getByRole("textbox", { name: "Track title" });
  expect(title).toHaveValue("Unlisted track");
  expect(title).toHaveFocus();
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
});

it("submits optional metadata without MBIDs and resets the manual form for another listen", async () => {
  const now = new Date(2026, 11, 7, 14, 30);
  openModal(now);
  const submitListen = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));

  enterManualTrack();
  const artist = screen.getByRole("textbox", { name: "Artist" });
  fireEvent.change(artist, { target: { value: "  " } });
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
  fireEvent.change(artist, { target: { value: "  Test artist  " } });
  fireEvent.change(screen.getByRole("textbox", { name: "Track title" }), {
    target: { value: "  Test track  " },
  });
  const preview = screen.getByText("Preview metadata").closest("details")!;
  expect(preview.open).toBe(false);
  expect(screen.queryByRole("textbox", { name: "Album" })).toBeNull();
  fireEvent.change(addOptionalField("Album"), {
    target: { value: "  Test album  " },
  });
  fireEvent.change(addOptionalField("Track number"), {
    target: { value: "  A1 " },
  });
  fireEvent.change(addOptionalField("Duration (seconds)"), {
    target: { value: "123" },
  });
  fireEvent.change(addOptionalField("Source URL"), {
    target: { value: "https://example.com/track" },
  });
  expect(
    screen.getByRole("button", { name: "Add optional field" })
  ).toBeDisabled();
  fireEvent.click(screen.getByText("Preview metadata"));
  await act(async () => {
    await jest.advanceTimersByTimeAsync(0);
  });
  const expectedMetadata = {
    track_name: "Test track",
    artist_name: "Test artist",
    release_name: "Test album",
    additional_info: {
      submission_client: "listenbrainz web",
      tracknumber: "A1",
      duration: 123,
      origin_url: "https://example.com/track",
    },
  };
  expect(JSON.parse(preview.querySelector("code")!.textContent!)).toEqual(
    expectedMetadata
  );
  fireEvent.click(screen.getByRole("button", { name: "Finishes at:" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Add another" }));
  const expectedTimestamp = now.getTime() / 1000 - 123;
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Submit 1 listen" }));
  });

  expect(submitListen).toHaveBeenCalledWith("test-token", "single", [
    {
      listened_at: expectedTimestamp,
      track_metadata: expectedMetadata,
    },
  ]);
  expect(screen.getByLabelText("Track title")).toHaveValue("");
  expect(screen.getByLabelText("Artist")).toHaveValue("");
  expect(screen.queryByLabelText("Album")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Track number")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Duration (seconds)")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Source URL")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Add optional field" })
  ).toBeEnabled();
  expect(screen.queryByText("Preview metadata")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
});

it("blocks invalid optional fields and clears the manual payload on a tab change", () => {
  openModal(new Date(2026, 11, 7, 14, 30));
  enterManualTrack();
  const duration = addOptionalField("Duration (seconds)");
  const url = addOptionalField("Source URL");
  fireEvent.change(duration, { target: { value: "1.5" } });
  expect(duration).toHaveAttribute("aria-invalid", "true");
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
  fireEvent.change(duration, { target: { value: "30" } });
  fireEvent.change(url, { target: { value: "ftp://example.com/track" } });
  expect(url).toHaveAttribute("aria-invalid", "true");
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
  fireEvent.change(url, { target: { value: "" } });
  expect(screen.getByRole("button", { name: "Submit 1 listen" })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: "Add album" }));
  expect(screen.getByRole("searchbox")).toBeInTheDocument();
  expect(screen.queryByLabelText("Track title")).not.toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
});

it("removes a field's value and makes the field available again", async () => {
  const now = new Date(2026, 11, 7, 14, 30);
  openModal(now);
  const submitListen = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));
  enterManualTrack();

  const album = addOptionalField("Album");
  expect(album).toHaveFocus();
  fireEvent.change(album, { target: { value: "An album" } });
  const picker = screen.getByRole("button", { name: "Add optional field" });
  fireEvent.click(picker);
  expect(
    screen.queryByRole("menuitem", { name: "Album" })
  ).not.toBeInTheDocument();
  const durationOption = screen.getByRole("menuitem", {
    name: "Duration (seconds)",
  });
  durationOption.focus();
  fireEvent.keyDown(durationOption, { key: "Escape", keyCode: 27 });
  expect(picker).toHaveFocus();
  expect(picker).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByRole("dialog")).toBeVisible();
  expect(album).toHaveValue("An album");

  fireEvent.change(addOptionalField("Duration (seconds)"), {
    target: { value: "1.5" },
  });
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
  fireEvent.click(
    screen.getByRole("button", { name: "Remove Duration (seconds)" })
  );
  expect(picker).toHaveFocus();
  expect(screen.getByRole("button", { name: "Submit 1 listen" })).toBeEnabled();

  fireEvent.click(screen.getByRole("button", { name: "Remove Album" }));
  expect(
    screen.queryByRole("textbox", { name: "Album" })
  ).not.toBeInTheDocument();
  expect(addOptionalField("Album")).toHaveValue("");

  await act(async () => submitForm());
  expect(submitListen).toHaveBeenCalledWith("test-token", "single", [
    {
      listened_at: now.getTime() / 1000,
      track_metadata: {
        track_name: "Test track",
        artist_name: "Test artist",
        additional_info: { submission_client: "listenbrainz web" },
      },
    },
  ]);
});

it("still submits a recording selected from MusicBrainz search", async () => {
  openModal(new Date(2026, 11, 7, 14, 30));
  const recordingId = "058e6b8c-7834-4635-bfab-da5e70f51031";
  const artistId = "152d8a7c-7159-49bf-92d2-ee4564e74d1e";
  jest.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(
      JSON.stringify([
        {
          recording_mbid: recordingId,
          recording_name: "Known track",
          artist_credit_name: "Known artist",
        },
      ]),
      { headers: { "Content-Type": "application/json" } }
    )
  );
  const recording: MusicBrainzRecordingWithReleasesAndRGs = {
    id: recordingId,
    title: "Known track",
    "first-release-date": "2021-04-16",
    length: 180000,
    video: false,
    disambiguation: "",
    releases: [],
    "artist-credit": [
      {
        name: "Known artist",
        joinphrase: "",
        artist: {
          id: artistId,
          name: "Known artist",
          "sort-name": "Known artist",
          disambiguation: "",
          type: null,
          "type-id": "",
        },
      },
    ],
  };
  const lookup = jest
    .spyOn(apiService, "lookupMBRecording")
    .mockResolvedValue(recording);
  const submitListen = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));

  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "Known track" },
  });
  await act(async () => {
    await jest.advanceTimersByTimeAsync(1500);
  });
  expect(
    screen.queryByRole("button", { name: "Enter track details manually" })
  ).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole("listbox"), {
    target: { value: recordingId },
  });
  await act(async () => {
    await jest.advanceTimersByTimeAsync(1500);
  });
  await act(async () => submitForm());

  expect(lookup).toHaveBeenCalledWith(
    recordingId,
    "artists+releases+release-groups"
  );
  expect(submitListen).toHaveBeenCalledWith("test-token", "single", [
    expect.objectContaining({
      track_metadata: expect.objectContaining({
        track_name: "Known track",
        artist_name: "Known artist",
        additional_info: expect.objectContaining({
          recording_mbid: recordingId,
          artist_mbids: [artistId],
        }),
      }),
    }),
  ]);
});

it("switches from track to album for a pasted release URL and submits the album track", async () => {
  const now = new Date(2026, 11, 7, 14, 30);
  openModal(now);
  const releaseId = "552e6b8c-7834-4635-bfab-da5e70f51031";
  const recordingId = "058e6b8c-7834-4635-bfab-da5e70f51031";
  const artistId = "152d8a7c-7159-49bf-92d2-ee4564e74d1e";
  const artistCredit = [
    {
      name: "Album artist",
      joinphrase: "",
      artist: {
        id: artistId,
        name: "Album artist",
        "sort-name": "Album artist",
        disambiguation: "",
        type: null,
        "type-id": "",
      },
    },
  ];
  const release: MusicBrainzRelease & WithMedia & WithArtistCredits = {
    id: releaseId,
    title: "Known album",
    packaging: "",
    "packaging-id": "",
    date: "2021-04-16",
    status: "Official",
    barcode: "",
    "status-id": "",
    disambiguation: "",
    quality: "normal",
    country: "",
    "artist-credit": artistCredit,
    media: [
      {
        title: "",
        position: 1,
        format: "Digital Media",
        "format-id": "",
        "track-offset": 0,
        "track-count": 1,
        tracks: [
          {
            id: "158e6b8c-7834-4635-bfab-da5e70f51031",
            number: "1",
            position: 1,
            length: 180000,
            title: "Album track",
            "artist-credit": artistCredit,
            recording: {
              id: recordingId,
              title: "Album track",
              "first-release-date": "2021-04-16",
              length: 180000,
              video: false,
              disambiguation: "",
            },
          },
        ],
      },
    ],
  };
  const lookup = jest
    .spyOn(apiService, "lookupMBRelease")
    .mockResolvedValue(release);
  const submit = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));

  const releaseUrl = `https://musicbrainz.org/release/${releaseId}`;
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: releaseUrl },
  });
  expect(screen.getByRole("button", { name: "Add album" })).toHaveAttribute(
    "aria-pressed",
    "true"
  );
  expect(screen.getByRole("searchbox")).toHaveValue(releaseUrl);
  await act(async () => {
    await jest.advanceTimersByTimeAsync(1500);
  });
  expect(lookup).toHaveBeenCalledWith(
    releaseId,
    "recordings+artist-credits+release-groups"
  );
  fireEvent.click(screen.getByRole("checkbox", { name: "Add another" }));
  await act(async () => submitForm());
  expect(submit).toHaveBeenCalledWith("test-token", "single", [
    expect.objectContaining({
      track_metadata: expect.objectContaining({
        track_name: "Album track",
        release_name: "Known album",
        additional_info: expect.objectContaining({
          release_mbid: releaseId,
          recording_mbid: recordingId,
          artist_mbids: [artistId],
        }),
      }),
    }),
  ]);
  expect(screen.getByRole("searchbox")).toHaveValue("");
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
});
