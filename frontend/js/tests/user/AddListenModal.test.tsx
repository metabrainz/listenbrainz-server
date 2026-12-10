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
  fireEvent.click(
    screen.getByRole("button", { name: "Enter track details manually" })
  );
  fireEvent.change(screen.getByRole("textbox", { name: "Track title" }), {
    target: { value: "Test track" },
  });
  fireEvent.change(screen.getByRole("textbox", { name: "Artist" }), {
    target: { value: "Test artist" },
  });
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
      expect.objectContaining({ listened_at: expectedDate.getTime() / 1000 }),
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

it("offers manual entry after an empty search and submits the trimmed details without MBIDs", async () => {
  const now = new Date(2026, 11, 7, 14, 30);
  openModal(now);
  jest.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify([]), {
      headers: { "Content-Type": "application/json" },
    })
  );
  const submitListen = jest
    .spyOn(apiService, "submitListens")
    .mockResolvedValue(new Response(null, { status: 200 }));
  const search = screen.getByRole("searchbox");

  expect(
    screen.getByRole("button", { name: "Enter track details manually" })
  ).toBeEnabled();
  fireEvent.change(search, { target: { value: "Unlisted track" } });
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
  fireEvent.change(screen.getByRole("textbox", { name: "Album (optional)" }), {
    target: { value: "  Test album  " },
  });
  fireEvent.click(screen.getByRole("checkbox", { name: "Add another" }));
  jest.setSystemTime(now);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Submit 1 listen" }));
  });

  expect(submitListen).toHaveBeenCalledWith("test-token", "single", [
    {
      listened_at: now.getTime() / 1000,
      track_metadata: {
        track_name: "Test track",
        artist_name: "Test artist",
        release_name: "Test album",
        additional_info: { submission_client: "listenbrainz web" },
      },
    },
  ]);
  expect(screen.getByRole("searchbox")).toHaveValue("");
  expect(screen.queryByRole("textbox", { name: "Track title" })).toBeNull();
  expect(
    screen.getByRole("button", { name: "Submit 0 listen" })
  ).toBeDisabled();
});

it("still submits a recording selected from MusicBrainz search", async () => {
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
    screen.getByRole("button", { name: "Enter track details manually" })
  ).toBeEnabled();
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
