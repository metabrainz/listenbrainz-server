import * as React from "react";
import { MemoryRouter } from "react-router";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import AlbumSearch from "../../src/search/AlbumSearch";
import ArtistSearch from "../../src/search/ArtistSearch";
import PlaylistSearch from "../../src/search/PlaylistSearch";
import TrackSearch from "../../src/search/TrackSearch";
import APIService from "../../src/utils/APIService";
import { queryClient, ReactQueryWrapper } from "../test-react-query";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

describe("Search results", () => {
  const api = new APIService("");

  function renderResults(results: React.ReactElement) {
    return renderWithProviders(
      <MemoryRouter>{results}</MemoryRouter>,
      { APIService: api },
      { wrapper: ReactQueryWrapper },
      false
    );
  }

  afterEach(() => {
    queryClient.clear();
    jest.restoreAllMocks();
  });

  it.each([ArtistSearch, AlbumSearch, TrackSearch, PlaylistSearch])(
    "%p announces an empty result without pagination",
    async (SearchResults) => {
      const empty = { count: 0, offset: 0 };
      jest
        .spyOn(api, "artistLookup")
        .mockResolvedValue({ ...empty, artists: [] });
      jest.spyOn(api, "albumLookup").mockResolvedValue({
        ...empty,
        "release-groups": [],
      });
      jest.spyOn(api, "recordingLookup").mockResolvedValue({
        ...empty,
        recordings: [],
      });
      jest.spyOn(api, "searchPlaylistsForUser").mockResolvedValue({
        count: 25,
        offset: 0,
        playlist_count: 0,
        playlists: [],
      });

      renderResults(<SearchResults searchQuery="nothere" />);

      expect(await screen.findByRole("status")).toHaveTextContent(
        "No search results found."
      );
      expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
    }
  );

  it("does not show empty results or pagination while loading or after an error", async () => {
    jest
      .spyOn(api, "artistLookup")
      .mockRejectedValue(new Error("Search failed"));
    renderResults(<ArtistSearch searchQuery="test" />);

    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(await screen.findByText("Search failed")).toBeInTheDocument();
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("still requests the next page when there are more results", async () => {
    const user = userEvent.setup();
    const lookup = jest.spyOn(api, "artistLookup").mockResolvedValue({
      count: 51,
      offset: 0,
      artists: [{ id: "1", name: "Example" }],
    });
    renderResults(<ArtistSearch searchQuery="test" />);

    await user.click(
      await screen.findByRole("button", { name: "Go to page 2" })
    );
    expect(lookup).toHaveBeenCalledWith("test", 50, 50);
  });
});
