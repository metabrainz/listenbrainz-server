import * as React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import ServicePermissionButton from "../../src/settings/music-services/details/components/ExternalServiceButton";

describe("Service permission button", () => {
  const props = {
    service: "lastfm" as const,
    current: "import",
    value: "disable",
    title: "Disable",
    details: "Stop importing new scrobbles",
    handlePermissionChange: jest.fn(),
  };

  it.each(["click", "Enter", "Space"])(
    "disables the service once using %s without submitting the connect form",
    async (activation) => {
      const user = userEvent.setup();
      const onSubmit = jest.fn((event) => event.preventDefault());
      render(
        <form onSubmit={onSubmit}>
          <ServicePermissionButton {...props} />
        </form>
      );
      const button = screen.getByRole("button", { name: /Disable/ });
      if (activation === "click") {
        await user.click(button);
      } else {
        await user.tab();
        expect(button).toHaveFocus();
        await user.keyboard(activation === "Enter" ? "{Enter}" : " ");
      }
      expect(props.handlePermissionChange).toHaveBeenCalledTimes(1);
      expect(props.handlePermissionChange).toHaveBeenCalledWith(
        "lastfm",
        "disable"
      );
      expect(onSubmit).not.toHaveBeenCalled();
    }
  );

  it("does not activate a disabled option", async () => {
    render(<ServicePermissionButton {...props} disabled />);
    const button = screen.getByRole("button", { name: /Disable/ });
    expect(button).toBeDisabled();
    await userEvent.click(button);
    expect(props.handlePermissionChange).not.toHaveBeenCalled();
  });

  it("does not repeat the action for the selected option", async () => {
    render(<ServicePermissionButton {...props} current="disable" />);
    const button = screen.getByRole("button", {
      name: /Disable/,
      pressed: true,
    });
    await userEvent.click(button);
    expect(props.handlePermissionChange).not.toHaveBeenCalled();
  });
});
