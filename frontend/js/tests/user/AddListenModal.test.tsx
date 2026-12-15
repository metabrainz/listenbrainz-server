import React from "react";
import NiceModal from "@ebay/nice-modal-react";
import { act, fireEvent, screen } from "@testing-library/react";
import { toast } from "react-toastify";

import AddListenModal from "../../src/user/components/AddListenModal";
import APIService from "../../src/utils/APIService";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

jest.mock("../../src/user/components/AddSingleListen", () => ({
  __esModule: true,
  default: function MockTrackSelector({
    onPayloadChange,
  }: {
    onPayloadChange: (listens: Listen[]) => void;
  }) {
    return (
      <button
        type="button"
        onClick={() =>
          onPayloadChange([
            {
              listened_at: 0,
              track_metadata: {
                track_name: "Test track",
                artist_name: "Test artist",
              },
            },
          ])
        }
      >
        Select test track
      </button>
    );
  },
}));

const apiService = new APIService("");

function openModal(now: Date) {
  jest.useFakeTimers();
  jest.setSystemTime(now);
  jest.spyOn(navigator, "languages", "get").mockReturnValue(["en-US"]);
  renderWithProviders(<NiceModal.Provider />, {
    APIService: apiService,
    currentUser: { name: "tester", auth_token: "test-token" },
  });
  act(() => {
    void NiceModal.show(AddListenModal);
  });
  return screen.getByRole("dialog");
}

afterEach(() => {
  jest.useRealTimers();
  jest.restoreAllMocks();
});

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

    fireEvent.click(screen.getByRole("button", { name: "Select test track" }));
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

  fireEvent.click(screen.getByRole("button", { name: "Select test track" }));
  const timestamp = dialog.querySelector<HTMLInputElement>(
    'input[type="datetime-local"]'
  )!;
  fireEvent.change(timestamp, { target: { value: "2026-12-07T15:00" } });
  submitForm();

  expect(showError).toHaveBeenCalledTimes(1);
  expect(submitListen).not.toHaveBeenCalled();
});
