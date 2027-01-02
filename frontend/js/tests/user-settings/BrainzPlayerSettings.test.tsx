import * as React from "react";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "../test-utils/rtl-test-utils";
import BrainzPlayerSettings from "../../src/settings/brainzplayer/BrainzPlayerSettings";
import { hasNotificationPermission } from "../../src/notifications/Notifications";
import { createBrainzPlayerSettings } from "../test-utils/BrainzPlayer-test-utils";

jest.mock("../../src/notifications/Notifications", () => ({
  ...jest.requireActual("../../src/notifications/Notifications"),
  hasNotificationPermission: jest.fn(() => Promise.resolve(true)),
}));

describe("BrainzPlayerSettings", () => {
  beforeEach(() => {
    (hasNotificationPermission as jest.Mock).mockClear();
  });

  it("requests notification permission when notifications are turned on", async () => {
    renderWithProviders(<BrainzPlayerSettings />, {
      userPreferences: {
        brainzplayer: createBrainzPlayerSettings({
          notificationsEnabled: false,
        }),
      },
    });
    const toggle = screen.getByRole<HTMLInputElement>("checkbox", {
      name: /show playback notifications/i,
    });
    expect(toggle.checked).toBe(false);

    await userEvent.click(toggle);

    expect(toggle.checked).toBe(true);
    expect(hasNotificationPermission).toHaveBeenCalledTimes(1);
  });

  it("does not request permission when notifications are turned off", async () => {
    renderWithProviders(<BrainzPlayerSettings />, {
      userPreferences: {
        brainzplayer: createBrainzPlayerSettings({
          notificationsEnabled: true,
        }),
      },
    });
    const toggle = screen.getByRole<HTMLInputElement>("checkbox", {
      name: /show playback notifications/i,
    });
    expect(toggle.checked).toBe(true);

    await userEvent.click(toggle);

    expect(toggle.checked).toBe(false);
    expect(hasNotificationPermission).not.toHaveBeenCalled();
  });
});

it("enables connected Bandcamp by default and lets the user disable it", async () => {
  renderWithProviders(<BrainzPlayerSettings />, {
    bandcampAuth: { username: "fan", md5_auth_token: "token", salt: "salt" },
    userPreferences: { brainzplayer: createBrainzPlayerSettings() },
  });
  const toggle = screen.getByRole<HTMLInputElement>("checkbox", {
    name: /bandcamp/i,
  });
  expect(toggle).toBeEnabled();
  expect(toggle).toBeChecked();
  await userEvent.click(toggle);
  expect(toggle).not.toBeChecked();
});

it("requires a Bandcamp connection before enabling playback", () => {
  renderWithProviders(<BrainzPlayerSettings />, {
    bandcampAuth: {},
    userPreferences: { brainzplayer: createBrainzPlayerSettings() },
  });
  expect(screen.getByRole("checkbox", { name: /bandcamp/i })).toBeDisabled();
});
