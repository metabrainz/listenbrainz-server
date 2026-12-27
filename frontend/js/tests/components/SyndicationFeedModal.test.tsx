import * as React from "react";
import NiceModal from "@ebay/nice-modal-react";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import SyndicationFeedModal, {
  SyndicationFeedModalProps,
} from "../../src/components/SyndicationFeedModal";

const baseUrl = "https://listenbrainz.org/syndication-feed/test";
const days: SyndicationFeedModalProps["options"] = [
  {
    type: "number",
    label: "Days",
    key: "days",
    min: 1,
    max: 30,
    defaultValue: 3,
  },
];

function renderFeed(options = days) {
  render(
    <NiceModal.Provider>
      <SyndicationFeedModal
        id="test-feed"
        defaultVisible
        feedTitle="Fresh Releases"
        baseUrl={baseUrl}
        options={options}
      />
    </NiceModal.Provider>
  );
}

describe("SyndicationFeedModal", () => {
  afterEach(() => {
    jest.restoreAllMocks();
  });

  it.each([
    ["", "Enter a whole number."],
    ["0", "Enter 1 or more."],
    ["31", "Enter 30 or less."],
    ["1.5", "Enter a whole number."],
    ["1e1", "Enter a whole number."],
  ])(
    "blocks invalid days %p and explains the error",
    async (value, message) => {
      renderFeed();
      const input = await screen.findByRole("spinbutton", { name: "Days" });
      fireEvent.change(input, { target: { value } });

      expect(input).toHaveAttribute("aria-invalid", "true");
      expect(input).toHaveAccessibleDescription(message);
      expect(screen.getByLabelText("Subscription URL")).toHaveValue("");
      expect(screen.getByRole("button", { name: "Copy" })).toBeDisabled();
    }
  );

  it("restores the correct link at both limits and copies the current value", async () => {
    const user = userEvent.setup();
    const writeText = jest.spyOn(navigator.clipboard, "writeText");
    renderFeed();
    const input = await screen.findByRole("spinbutton", { name: "Days" });
    const url = screen.getByLabelText("Subscription URL");
    expect(url).toHaveValue(`${baseUrl}?days=3`);

    await user.clear(input);
    await user.type(input, "1");
    expect(url).toHaveValue(`${baseUrl}?days=1`);
    await user.clear(input);
    await user.type(input, "30");
    expect(input).not.toBeInvalid();
    expect(url).toHaveValue(`${baseUrl}?days=30`);
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith(`${baseUrl}?days=30`);
    await user.clear(input);
    expect(screen.getByRole("button", { name: "Copy" })).toBeDisabled();
  });

  it("preserves dropdown selections when a count without a maximum is corrected", async () => {
    const user = userEvent.setup();
    renderFeed([
      {
        type: "dropdown",
        label: "Time range",
        key: "range",
        values: [
          { id: "week", value: "week" },
          { id: "month", value: "month" },
        ],
      },
      {
        type: "number",
        label: "Count",
        key: "count",
        min: 1,
        defaultValue: 10,
      },
    ]);
    const count = await screen.findByRole("spinbutton", { name: "Count" });
    await user.selectOptions(screen.getByRole("combobox"), "month");
    await user.clear(count);
    await user.type(count, "0");
    expect(screen.getByRole("button", { name: "Copy" })).toBeDisabled();
    await user.clear(count);
    await user.type(count, "50");
    expect(screen.getByLabelText("Subscription URL")).toHaveValue(
      `${baseUrl}?range=month&count=50`
    );
  });

  it("keeps the original URL for feeds without options", async () => {
    renderFeed([]);
    expect(await screen.findByLabelText("Subscription URL")).toHaveValue(
      baseUrl
    );
    expect(screen.getByRole("button", { name: "Copy" })).toBeEnabled();
  });
});
