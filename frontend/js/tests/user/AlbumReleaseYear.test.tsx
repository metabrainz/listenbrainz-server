import React from "react";
import NiceModal from "@ebay/nice-modal-react";
import { act, screen } from "@testing-library/react";

import AddAlbumListens from "../../src/user/components/AddAlbumListens";
import MultiTrackMBIDMappingModal from "../../src/settings/link-listens/MultiTrackMBIDMappingModal";
import APIService from "../../src/utils/APIService";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

const releaseMBID = "52e7fc61-fcf3-4b46-ac72-38e9644bf982";
const apiService = new APIService("");

// MusicBrainz dates can have a year only, a year and month, or the full date
const dates = ["1997", "1997-01", "1997-01-01"];

function mockRelease(date: string) {
  jest.spyOn(apiService, "lookupMBRelease").mockResolvedValue({
    id: releaseMBID,
    title: "OK Computer",
    date,
    media: [{ position: 1, tracks: [] }],
    "artist-credit": [{ name: "Radiohead", joinphrase: "" }],
  } as any);
}

beforeEach(() => {
  jest.useFakeTimers();
});

afterEach(() => {
  jest.useRealTimers();
});

// Only fails without the fix when TZ is behind UTC, e.g. TZ=America/New_York
// The search box waits 1.5s before looking up a pasted MBID
async function expectReleaseYear() {
  await act(() => jest.advanceTimersByTimeAsync(1500));
  expect(screen.getByText("(1997)")).toBeInTheDocument();
}

it.each(dates)("shows the year of %s in Add listens", async (date) => {
  mockRelease(date);
  renderWithProviders(
    <AddAlbumListens
      onPayloadChange={jest.fn()}
      switchMode={jest.fn()}
      initialText={releaseMBID}
    />,
    { APIService: apiService }
  );
  await expectReleaseYear();
});

it.each(dates)("shows the year of %s in Link listens", async (date) => {
  mockRelease(date);
  renderWithProviders(<NiceModal.Provider />, { APIService: apiService });
  act(() => {
    NiceModal.show(MultiTrackMBIDMappingModal, {
      releaseName: releaseMBID,
      unlinkedListens: [],
    });
  });
  await expectReleaseYear();
});
