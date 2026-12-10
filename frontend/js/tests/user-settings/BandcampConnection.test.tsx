import * as React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Accordion } from "react-bootstrap";
import GlobalAppContext, {
  defaultGlobalContext,
} from "../../src/utils/GlobalAppContext";
import BandcampConnection from "../../src/settings/music-services/details/components/BandcampConnection";

function mount(connected = false, userHasEmail = true) {
  return render(
    <GlobalAppContext.Provider
      value={{
        ...defaultGlobalContext,
        bandcampAuth: {
          username: "fan",
          md5_auth_token: "token",
          salt: "salt",
        },
      }}
    >
      <Accordion defaultActiveKey="bandcamp">
        <BandcampConnection connected={connected} userHasEmail={userHasEmail} />
      </Accordion>
    </GlobalAppContext.Provider>
  );
}

beforeEach(() => {
  global.fetch = jest.fn();
});

test("connects with Subsonic credentials and clears the password on failure", async () => {
  (fetch as jest.Mock).mockResolvedValue({
    ok: false,
    json: async () => ({ error: "Invalid Subsonic credentials" }),
  });
  mount();
  await userEvent.type(
    screen.getByLabelText("Subsonic password"),
    "bad-password"
  );
  await userEvent.click(
    screen.getByRole("button", { name: /^Connect to Bandcamp/ })
  );
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Invalid Subsonic credentials"
  );
  expect(fetch).toHaveBeenCalledWith(
    "/settings/music-services/bandcamp/connect/",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ username: "fan", password: "bad-password" }),
    })
  );
  expect(screen.getByLabelText("Subsonic password")).toHaveValue("");
  expect(
    screen.getByRole("button", { name: /^Connect to Bandcamp/ })
  ).toBeEnabled();
});

test("lets connected users edit credentials and discard changes", async () => {
  mount(true);
  expect(screen.getByLabelText("Subsonic username")).toHaveValue("fan");
  expect(screen.getByLabelText("Subsonic username")).toHaveAttribute(
    "readonly"
  );
  await userEvent.click(screen.getByRole("button", { name: "Edit" }));
  expect(screen.getByLabelText("Subsonic username")).toHaveValue("fan");
  expect(screen.getByLabelText("Subsonic password")).toHaveValue("");
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  await userEvent.clear(screen.getByLabelText("Subsonic username"));
  await userEvent.type(screen.getByLabelText("Subsonic username"), "other-fan");
  await userEvent.type(
    screen.getByLabelText("Subsonic password"),
    "new-password"
  );
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByLabelText("Subsonic username")).toHaveValue("fan");
  expect(screen.getByLabelText("Subsonic username")).toHaveAttribute(
    "readonly"
  );
  expect(fetch).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Edit" }));
  expect(screen.getByLabelText("Subsonic password")).toHaveValue("");
});

test("allows disconnecting even without a verified email", async () => {
  (fetch as jest.Mock).mockResolvedValue({
    ok: false,
    json: async () => ({ error: "Try again" }),
  });
  mount(true, false);
  expect(screen.getByRole("button", { name: "Edit" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: /^Disable/ }));
  await waitFor(() =>
    expect(fetch).toHaveBeenCalledWith(
      "/settings/music-services/bandcamp/disconnect/",
      expect.objectContaining({ method: "POST" })
    )
  );
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again");
});

test("requires a verified email for connecting", () => {
  mount(false, false);
  expect(
    screen.getByRole("button", { name: /^Connect to Bandcamp/ })
  ).toBeDisabled();
});
