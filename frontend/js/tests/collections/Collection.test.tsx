import * as React from "react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import CollectionPage from "../../src/collections/Collection";
import { renderWithProviders } from "../test-utils/rtl-test-utils";
import { ReactQueryWrapper, queryClient } from "../test-react-query";

jest.unmock("react-toastify");

const COLLECTION_MBID = "11111111-1111-4111-8111-111111111111";
const TOTAL_TRACKS = 200;

const makeTracks = (offset: number, count: number) =>
  Array.from({ length: count }, (_, i) => ({
    recording_mbid: `00000000-0000-4000-8000-${String(offset + i).padStart(
      12,
      "0"
    )}`,
    title: `Song ${offset + i}`,
    artist_credit_name: "Artist",
    length: 180000,
  }));

const firstPage = {
  collection: {
    mbid: COLLECTION_MBID,
    name: "Road trip",
    public: true,
    entity_type: "recording",
  },
  track_count: TOTAL_TRACKS,
  count: 100,
  offset: 0,
  tracks: makeTracks(0, 100),
  items: [],
  cover_art: null,
};

const renderCollectionPage = () => {
  const router = createMemoryRouter(
    [
      {
        path: "/collection/:collectionMBID/",
        element: <CollectionPage />,
        loader: () => firstPage,
      },
    ],
    { initialEntries: [`/collection/${COLLECTION_MBID}/`] }
  );
  return renderWithProviders(
    <RouterProvider router={router} />,
    {},
    { wrapper: ReactQueryWrapper },
    false
  );
};

describe("CollectionPage", () => {
  let fetchSpy: jest.SpyInstance | undefined;
  let rectSpy: jest.SpyInstance | undefined;

  beforeEach(() => {
    queryClient.clear();
    window.scrollTo = jest.fn();
    Object.defineProperty(window, "scrollY", { value: 0, configurable: true });
  });

  afterEach(() => {
    fetchSpy?.mockRestore();
    rectSpy?.mockRestore();
  });

  it("stops loading pages and lets the user retry when a page request fails", async () => {
    const pageRequests: string[] = [];
    fetchSpy = jest
      .spyOn(window, "fetch")
      .mockImplementation(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("offset=0")) {
          return new Response(JSON.stringify(firstPage), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }
        if (url.includes("/collection/")) {
          pageRequests.push(url);
          return new Response(JSON.stringify({ error: "boom" }), {
            status: 500,
            headers: { "Content-Type": "application/json" },
          });
        }
        throw new Error(`Unexpected request to ${url}`);
      });

    const user = userEvent.setup();
    renderCollectionPage();
    const saveButton = await screen.findByRole("button", {
      name: "Save as playlist",
    });

    await user.click(saveButton);

    await screen.findByText("Could not create playlist");
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Save as playlist" })
      ).toBeEnabled()
    );
    // The failed page must not be requested again.
    const requestsAfterFailure = pageRequests.length;
    await new Promise((resolve) => {
      setTimeout(resolve, 200);
    });
    expect(pageRequests).toHaveLength(requestsAfterFailure);
  }, 15000);

  it("keeps rows that are on screen when the list starts below a tall header", async () => {
    const HEADER_HEIGHT = 600;
    const ROW_HEIGHT = 50;
    rectSpy = jest
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function rect(this: HTMLElement) {
        // The list container starts below the header; every row is ROW_HEIGHT tall.
        const top = this.hasAttribute("data-index")
          ? 0
          : HEADER_HEIGHT - window.scrollY;
        return {
          top,
          bottom: top + ROW_HEIGHT,
          left: 0,
          right: 0,
          width: 1000,
          height: ROW_HEIGHT,
          x: 0,
          y: top,
          toJSON: () => ({}),
        } as DOMRect;
      });

    renderCollectionPage();
    await screen.findByText("Song 0");

    // 1,000px down the page is only 400px into the list, so row 8 (400px / 50px) is on screen.
    await act(async () => {
      Object.defineProperty(window, "scrollY", {
        value: 1000,
        configurable: true,
      });
      window.dispatchEvent(new Event("scroll"));
    });

    expect(await screen.findByText("Song 8")).toBeInTheDocument();
  });
});
