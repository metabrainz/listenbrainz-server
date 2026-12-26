import * as React from "react";
import { render, screen } from "@testing-library/react";
import { BrowserRouter } from "react-router";
import RecentDonorsCard from "../../src/recent/components/RecentDonors";
import { ReactQueryWrapper } from "../test-react-query";

const baseDonor: DonationInfoWithPinnedRecording = {
  id: 1,
  donated_at: "",
  donation: 42,
  currency: "eur",
  musicbrainz_id: "Foo",
  is_listenbrainz_user: true,
  listenCount: 1234,
  playlistCount: 12,
  pinnedRecording: null,
};

const renderCard = (donors: DonationInfoWithPinnedRecording[]) =>
  render(
    <BrowserRouter>
      <ReactQueryWrapper>
        <RecentDonorsCard donors={donors} />
      </ReactQueryWrapper>
    </BrowserRouter>
  );

describe("RecentDonorsCard", () => {
  it("shows a donor's listen and playlist counts with links", () => {
    renderCard([baseDonor]);

    const listens = screen.getByRole("link", { name: /1.2K Listens/ });
    expect(listens).toHaveAttribute("href", "/user/Foo/stats/?range=all_time");
    expect(listens).toHaveAttribute("title", "See Foo's stats");

    const playlists = screen.getByRole("link", { name: /12 Playlists/ });
    expect(playlists).toHaveAttribute("href", "/user/Foo/playlists/");
  });

  it("keeps both count links alongside a long pinned track title", () => {
    const username = "LongUserNameWithNoSpaces";
    const trackName = "AReallyLongUnbrokenRecordingTitleForTesting";
    renderCard([
      {
        ...baseDonor,
        musicbrainz_id: username,
        pinnedRecording: {
          created: 1605927742,
          pinned_until: 1605927893,
          recording_mbid: "recording_mbid",
          row_id: 1,
          track_metadata: {
            artist_name: "Artist",
            track_name: trackName,
            additional_info: { recording_mbid: "recording_mbid" },
          },
        },
      },
    ]);

    const track = screen.getByRole("link", { name: trackName });
    expect(track).toHaveAttribute("href", "/track/recording_mbid");
    expect(screen.getByRole("link", { name: /1.2K Listens/ })).toHaveAttribute(
      "href",
      `/user/${username}/stats/?range=all_time`
    );
    expect(screen.getByRole("link", { name: /12 Playlists/ })).toHaveAttribute(
      "href",
      `/user/${username}/playlists/`
    );
  });

  it("hides counts that are zero", () => {
    renderCard([{ ...baseDonor, playlistCount: 0 }]);

    expect(screen.getByText(/1.2K Listens/)).toBeInTheDocument();
    expect(screen.queryByText(/playlists/i)).not.toBeInTheDocument();
  });

  it("shows no stats, and no stray 0, when both counts are zero", () => {
    renderCard([{ ...baseDonor, listenCount: 0, playlistCount: 0 }]);

    expect(screen.queryByText(/listens/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/playlists/i)).not.toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("shows no stats for donors who aren't ListenBrainz users", () => {
    renderCard([
      {
        ...baseDonor,
        is_listenbrainz_user: false,
        listenCount: null,
        playlistCount: null,
      },
    ]);

    expect(screen.queryByText(/listens/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/playlists/i)).not.toBeInTheDocument();
  });
});
