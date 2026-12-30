import * as React from "react";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper } from "../test-react-query";
import FlairsSettings from "../../src/settings/flairs/FlairsSettings";
import APIService from "../../src/utils/APIService";
import {
  FlairDisplayPreferenceEnum,
  FlairEnum,
} from "../../src/utils/constants";

describe("FlairsSettings", () => {
  const originalFetch = global.fetch;

  beforeEach(() => {
    jest.useFakeTimers();
    global.fetch = jest.fn().mockResolvedValue({
      text: jest.fn().mockResolvedValue("0,30"),
    } as unknown as Response);
  });

  afterEach(() => {
    jest.useRealTimers();
    global.fetch = originalFetch;
    jest.restoreAllMocks();
  });

  it("renders display preference dropdown and sends both flair and preference on change", async () => {
    const apiService = new APIService("");
    const submitSpy = jest
      .spyOn(apiService, "submitFlairPreferences")
      .mockResolvedValue(200);
    jest.spyOn(apiService, "getUserFlairs").mockResolvedValue({
      FNORD: FlairEnum.Wave,
    });

    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });

    renderWithProviders(
      <ReactQueryWrapper>
        <FlairsSettings />
      </ReactQueryWrapper>,
      {
        APIService: apiService,
        flair: FlairEnum.Wave,
        flairDisplayPreference: FlairDisplayPreferenceEnum.All,
      }
    );

    expect(
      screen.getByRole("heading", { name: "Flair display preference" })
    ).toBeInTheDocument();

    const displaySelect = screen.getByLabelText(
      "Control how flairs appear across the site:"
    );
    await user.selectOptions(
      displaySelect,
      FlairDisplayPreferenceEnum.NoAnimations
    );

    expect(submitSpy).toHaveBeenCalledWith(
      "never_gonna",
      FlairEnum.Wave,
      FlairDisplayPreferenceEnum.NoAnimations
    );

    await user.selectOptions(
      displaySelect,
      FlairDisplayPreferenceEnum.Disabled
    );

    expect(submitSpy).toHaveBeenLastCalledWith(
      "never_gonna",
      FlairEnum.Wave,
      FlairDisplayPreferenceEnum.Disabled
    );
  });

  it("allows setting flair to None and sends both empty flair and current display preference", async () => {
    const apiService = new APIService("");
    const submitSpy = jest
      .spyOn(apiService, "submitFlairPreferences")
      .mockResolvedValue(200);
    jest.spyOn(apiService, "getUserFlairs").mockResolvedValue({
      FNORD: FlairEnum.Wave,
    });

    const user = userEvent.setup({ advanceTimers: jest.advanceTimersByTime });

    renderWithProviders(
      <ReactQueryWrapper>
        <FlairsSettings />
      </ReactQueryWrapper>,
      {
        APIService: apiService,
        flair: FlairEnum.Wave,
        flairDisplayPreference: FlairDisplayPreferenceEnum.NoAnimations,
      }
    );

    // Wait for nag-check useEffect to settle before interacting
    await waitFor(() => {
      expect(global.fetch).toHaveBeenCalled();
    });

    const selectInput = screen.getByRole("combobox", { name: "Flair" });
    await user.click(selectInput);
    const noneOption = screen.getByText("None");
    await user.click(noneOption);

    act(() => {
      jest.advanceTimersByTime(3000);
    });

    await waitFor(() => {
      expect(submitSpy).toHaveBeenCalledWith(
        "never_gonna",
        FlairEnum.None,
        FlairDisplayPreferenceEnum.NoAnimations
      );
    });
  });
});
