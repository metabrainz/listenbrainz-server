import * as React from "react";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { RouterProvider, createMemoryRouter } from "react-router";
import MusicServices from "../../src/settings/music-services/details/MusicServices";
import { renderWithProviders } from "../test-utils/rtl-test-utils";

const loaderData = {
  user_has_email: true,
  current_spotify_permissions: "both",
  current_critiquebrainz_permissions: "disable",
  current_soundcloud_permissions: "disable",
  current_apple_permissions: "disable",
  current_lastfm_permissions: "disable",
  current_funkwhale_permission: "disable",
  funkwhale_host_urls: [],
  current_navidrome_permissions: "disable",
  current_librefm_permissions: "disable",
};

const openSpotifyCard = async (data: Record<string, unknown>) => {
  const router = createMemoryRouter(
    [{ path: "/", element: <MusicServices />, loader: () => data }],
    { initialEntries: ["/"] }
  );
  renderWithProviders(<RouterProvider router={router} />, {}, {}, false);
  await userEvent.click(await screen.findByText("Spotify"));
  await screen.findByText(/Connect to your Spotify account/);
};

describe("MusicServices", () => {
  it("shows which Spotify account is connected", async () => {
    await openSpotifyCard({
      ...loaderData,
      current_spotify_settings: { external_user_id: "spotify-account-id" },
    });
    const link = screen.getByRole("link", { name: "spotify-account-id" });
    expect(link).toHaveAttribute(
      "href",
      "https://open.spotify.com/user/spotify-account-id"
    );
  });

  it("does not show a Spotify account when Spotify is disabled", async () => {
    await openSpotifyCard({
      ...loaderData,
      current_spotify_permissions: "disable",
      current_spotify_settings: { external_user_id: "spotify-account-id" },
    });
    expect(
      screen.queryByText(/Connected to the Spotify account/)
    ).not.toBeInTheDocument();
  });
});
