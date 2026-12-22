import * as React from "react";
import { fireEvent, screen } from "@testing-library/react";
import Choropleth from "../../../src/user/stats/components/Choropleth";
import * as userArtistMapResponse from "../../__mocks__/userArtistMap.json";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

const width = 400;
const height = 200;

jest.mock("@nivo/core", () => ({
  ...jest.requireActual("@nivo/core"),
  ResponsiveWrapper: ({ children }: any) =>
    children({ width: 400, height: 200 }),
}));

const data = userArtistMapResponse.payload.artist_map.map((country) => ({
  id: country.country,
  value: country.artist_count,
  artists: [],
}));

const renderMap = () =>
  renderWithProviders(<Choropleth data={data} selectedMetric="artist" />);

const getMap = () => screen.getByTestId("Choropleth");

const getCountry = () =>
  // eslint-disable-next-line testing-library/no-node-access
  getMap().querySelector("path[stroke-linejoin]") as SVGPathElement;

// Position on screen of the first point of the country's outline
const getCountryPosition = () =>
  getCountry()
    .getAttribute("d")!
    .match(/^M([-\d.]+),([-\d.]+)/)!
    .slice(1)
    .map(Number);

const zoomIn = () => fireEvent.click(screen.getByTitle("Zoom in"));

const pointer = (
  type: string,
  clientX: number,
  clientY: number,
  button = 0
) => {
  const event = new MouseEvent(type, {
    bubbles: true,
    clientX,
    clientY,
    button,
  });
  Object.assign(event, { isPrimary: true, pointerId: 1 });
  fireEvent(getCountry(), event);
};

const drag = (deltaX: number, deltaY: number) => {
  pointer("pointerdown", 100, 100);
  pointer("pointermove", 100 + deltaX, 100 + deltaY);
  pointer("pointerup", 100 + deltaX, 100 + deltaY);
  fireEvent.click(getCountry());
};

describe("Choropleth zoom", () => {
  let boundsSpy: jest.SpyInstance;

  beforeEach(() => {
    boundsSpy = jest
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockReturnValue({ width, height, left: 0, top: 0 } as DOMRect);
    // jsdom does not implement pointer capture
    Element.prototype.setPointerCapture = jest.fn();
  });

  afterEach(() => {
    boundsSpy.mockRestore();
  });

  it("zooms in and out around the center of the map", () => {
    renderMap();
    const [x, y] = getCountryPosition();
    expect(screen.getByTitle("Zoom out")).toBeDisabled();
    expect(screen.getByTitle("Reset zoom")).toBeDisabled();

    zoomIn();
    let [newX, newY] = getCountryPosition();
    expect(newX - width / 2).toBeCloseTo(2 * (x - width / 2), 1);
    expect(newY - height / 2).toBeCloseTo(2 * (y - height / 2), 1);

    fireEvent.click(screen.getByTitle("Zoom out"));
    [newX, newY] = getCountryPosition();
    expect(newX).toBeCloseTo(x, 1);
    expect(newY).toBeCloseTo(y, 1);
  });

  it("stops zooming in at the maximum zoom", () => {
    renderMap();
    zoomIn();
    zoomIn();
    expect(screen.getByTitle("Zoom in")).toBeEnabled();
    zoomIn();
    expect(screen.getByTitle("Zoom in")).toBeDisabled();
  });

  it("moves the map when dragging, and resets it", () => {
    renderMap();
    const initialPosition = getCountryPosition();
    zoomIn();
    const [x, y] = getCountryPosition();

    drag(30, -20);
    const [newX, newY] = getCountryPosition();
    expect(newX - x).toBeCloseTo(30, 1);
    expect(newY - y).toBeCloseTo(-20, 1);

    fireEvent.click(screen.getByTitle("Reset zoom"));
    expect(getCountryPosition()).toEqual(initialPosition);
  });

  it("does not let the map be dragged out of sight", () => {
    renderMap();
    zoomIn();
    const [x, y] = getCountryPosition();
    drag(5000, 5000);
    const [newX, newY] = getCountryPosition();
    expect(newX - x).toBeCloseTo(width / 2, 1);
    expect(newY - y).toBeCloseTo(height / 2, 1);
  });

  it("does not move the map when it is not zoomed in", () => {
    renderMap();
    const initialPosition = getCountryPosition();
    drag(30, 20);
    expect(getCountryPosition()).toEqual(initialPosition);
  });

  it("does not move the map with the right mouse button", () => {
    renderMap();
    zoomIn();
    const position = getCountryPosition();
    pointer("pointerdown", 100, 100, 2);
    pointer("pointermove", 150, 150);
    expect(getCountryPosition()).toEqual(position);
  });

  it("closes the country details when dragging, and does not open them", () => {
    renderMap();
    zoomIn();
    fireEvent.click(getCountry());
    expect(screen.getByLabelText(/^Country details/)).toBeInTheDocument();

    drag(30, 20);
    expect(screen.queryByLabelText(/^Country details/)).toBeNull();
  });

  it("still opens the country details when the pointer barely moves", () => {
    renderMap();
    zoomIn();
    const position = getCountryPosition();
    drag(2, 2);
    expect(screen.getByLabelText(/^Country details/)).toBeInTheDocument();
    expect(getCountryPosition()).toEqual(position);
  });
});
