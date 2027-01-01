import * as React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Provider as JotaiProvider } from "jotai";

import APIService from "../../../src/utils/APIService";
import FreshReleases from "../../../src/explore/fresh-releases/FreshReleases";
import ReleaseFilters from "../../../src/explore/fresh-releases/components/ReleaseFilters";
import * as sitewideData from "../../__mocks__/freshReleasesSitewideData.json";
import * as userData from "../../__mocks__/freshReleasesUserData.json";
import * as sitewideFilters from "../../__mocks__/freshReleasesSitewideFilters.json";
import * as userDisplayFilters from "../../__mocks__/freshReleasesDisplaySettings.json";
import RecordingFeedbackManager from "../../../src/utils/RecordingFeedbackManager";
import * as utils from "../../../src/utils/utils";

import type { GlobalAppContextT } from "../../../src/utils/GlobalAppContext";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";

const freshReleasesProps = {
  user: {
    name: "chinmaykunkikar",
    id: 1,
  },
  profileUrl: "/user/chinmaykunkikar/",
  spotify: {
    access_token: "access-token",
    permission: ["streaming", "user-read-email", "user-read-private"],
  },
  youtube: {
    api_key: "fake-api-key",
  },
};

const { youtube, spotify, user } = freshReleasesProps;

// Create a new instance of GlobalAppContext
const mountOptions: { context: GlobalAppContextT } = {
  context: {
    APIService: new APIService("foo"),
    websocketsUrl: "",
    youtubeAuth: youtube as YoutubeUser,
    spotifyAuth: spotify as SpotifyUser,
    currentUser: user,
    recordingFeedbackManager: new RecordingFeedbackManager(
      new APIService("foo"),
      { name: "Fnord" }
    ),
  },
};

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: false,
    },
  },
});

window.scrollTo = jest.fn();

describe("FreshReleases", () => {
  beforeAll(() => {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      value: jest.fn().mockImplementation((query) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: jest.fn(), // Deprecated
        removeListener: jest.fn(), // Deprecated
        addEventListener: jest.fn(),
        removeEventListener: jest.fn(),
        dispatchEvent: jest.fn(),
      })),
    });
  });
  afterEach(() => {
    queryClient.cancelQueries();
    queryClient.clear();
    localStorage.clear();
  });

  it("renders the page correctly", async () => {
    const mockFetchUserFreshReleases = jest.fn().mockResolvedValue({
      json: () => userData,
    });
    mountOptions.context.APIService.fetchUserFreshReleases = mockFetchUserFreshReleases;

    renderWithProviders(
      <QueryClientProvider client={queryClient}>
        <FreshReleases />
      </QueryClientProvider>,
      mountOptions.context
    );

    await waitFor(() => {
      expect(mockFetchUserFreshReleases).toHaveBeenCalledWith(
        "chinmaykunkikar",
        7,
        true,
        true,
        "release_date"
      );
    });

    expect(screen.getByText("Fresh Releases")).toBeInTheDocument();
  });

  it("changes the sort using the styled dropdown", async () => {
    const mockFetchUserFreshReleases = jest.fn().mockResolvedValue({
      payload: userData.payload,
    });
    mountOptions.context.APIService.fetchUserFreshReleases = mockFetchUserFreshReleases;
    const userEventInstance = userEvent.setup();

    renderWithProviders(
      <QueryClientProvider client={queryClient}>
        <FreshReleases />
      </QueryClientProvider>,
      mountOptions.context
    );

    await waitFor(() => {
      expect(mockFetchUserFreshReleases).toHaveBeenCalledWith(
        "chinmaykunkikar",
        7,
        true,
        true,
        "release_date"
      );
    });

    await userEventInstance.click(
      screen.getByRole("button", { name: "Sort By: Release Date" })
    );
    await userEventInstance.click(
      screen.getByRole("button", { name: "Artist" })
    );

    await waitFor(() => {
      expect(mockFetchUserFreshReleases).toHaveBeenCalledWith(
        "chinmaykunkikar",
        7,
        true,
        true,
        "artist_credit_name"
      );
    });
  });

  it("renders sitewide fresh releases page, including timeline component", async () => {
    const mockFetchSitewideFreshReleases = jest
      .fn()
      .mockResolvedValue(sitewideData);
    mountOptions.context.APIService.fetchSitewideFreshReleases = mockFetchSitewideFreshReleases;

    const mockFetchUserFreshReleases = jest.fn().mockResolvedValue({
      json: () => userData,
    });
    mountOptions.context.APIService.fetchUserFreshReleases = mockFetchUserFreshReleases;

    renderWithProviders(
      <QueryClientProvider client={queryClient}>
        <FreshReleases />
      </QueryClientProvider>,
      mountOptions.context
    );

    await waitFor(() => {
      expect(mockFetchUserFreshReleases).toHaveBeenCalled();
    });

    expect(screen.getByText("Fresh Releases")).toBeInTheDocument();

    await userEvent.click(screen.getByTestId("sitewide-releases-pill"));

    await waitFor(() => {
      expect(mockFetchSitewideFreshReleases).toHaveBeenCalled();
    });
    expect(
      screen.getByTestId("sidebar-header-fresh-releases")
    ).toBeInTheDocument();
  });

  it("renders filters correctly", async () => {
    const setFilteredList = jest.fn();
    const toggleSettings = jest.fn();
    const releaseCardGridRef: React.RefObject<HTMLDivElement> = React.createRef();

    renderWithProviders(
      <ReleaseFilters
        releaseTags={sitewideFilters.releaseTags}
        releaseTypes={sitewideFilters.releaseTypes}
        displaySettings={userDisplayFilters}
        releases={sitewideData.payload.releases}
        filteredList={sitewideData.payload.releases}
        setFilteredList={setFilteredList}
        toggleSettings={toggleSettings}
        releaseCardGridRef={releaseCardGridRef}
        pageType="sitewide"
      />
    );

    expect(
      screen.getByTestId("sidebar-header-fresh-releases")
    ).toBeInTheDocument();
  });

  it("hides special-purpose artists by default and shows them when toggled", async () => {
    const normalRelease = {
      artist_credit_name: "Real Artist",
      artist_mbids: ["e148e786-f078-49e2-a9fb-fd044bd68905"],
      caa_id: null,
      caa_release_mbid: null,
      release_date: "2023-07-26",
      release_group_mbid: "bfbed4d8-09a1-4222-a4a9-e10c07e1be62",
      release_group_primary_type: "Album",
      release_mbid: "11111111-1111-1111-1111-111111111111",
      release_name: "Real Album",
      release_tags: [],
      listen_count: 0,
    };
    // [unknown] is an official Special Purpose Artist and should be hidden by default
    const specialPurposeRelease = {
      ...normalRelease,
      artist_credit_name: "[unknown]",
      artist_mbids: ["125ec42a-7229-4250-afc5-e057484327fe"],
      release_mbid: "22222222-2222-2222-2222-222222222222",
      release_name: "Mystery Release",
    };
    const releases: Array<FreshReleaseItem> = [
      normalRelease,
      specialPurposeRelease,
    ];
    const emptyTags: Array<string> = [];
    const emptyTypes: Array<string> = [];

    // Mirror how FreshReleases drives the component: filteredList is parent state.
    function FiltersHarness() {
      const [filteredList, setFilteredList] = React.useState<
        Array<FreshReleaseItem>
      >(releases);
      const releaseCardGridRef = React.createRef<HTMLDivElement>();
      return (
        <>
          <div data-testid="filtered-names">
            {filteredList.map((r) => r.release_name).join(",")}
          </div>
          <ReleaseFilters
            releaseTags={emptyTags}
            releaseTypes={emptyTypes}
            displaySettings={userDisplayFilters}
            releases={releases}
            filteredList={filteredList}
            setFilteredList={setFilteredList}
            toggleSettings={jest.fn()}
            releaseCardGridRef={releaseCardGridRef}
            pageType="sitewide"
          />
        </>
      );
    }

    renderWithProviders(<FiltersHarness />);

    // By default the special-purpose release is filtered out.
    await waitFor(() =>
      expect(screen.getByTestId("filtered-names").textContent).not.toContain(
        "Mystery Release"
      )
    );
    expect(screen.getByTestId("filtered-names").textContent).toContain(
      "Real Album"
    );

    // Turning the toggle on brings special-purpose artists back.
    await userEvent.click(
      screen.getByLabelText("Releases by special-purpose artists")
    );
    await waitFor(() =>
      expect(screen.getByTestId("filtered-names").textContent).toContain(
        "Mystery Release"
      )
    );
    expect(screen.getByTestId("filtered-names").textContent).toContain(
      "Real Album"
    );
  });

  it("hides a release when any of its credited artists is special-purpose", async () => {
    // A collaboration where only one of the two artists is a special-purpose
    // artist ([unknown]) should still be hidden by default (`.some()` match).
    const collabRelease: FreshReleaseItem = {
      artist_credit_name: "Real Artist feat. [unknown]",
      artist_mbids: [
        "e148e786-f078-49e2-a9fb-fd044bd68905",
        "125ec42a-7229-4250-afc5-e057484327fe", // [unknown]
      ],
      caa_id: null,
      caa_release_mbid: null,
      release_date: "2023-07-26",
      release_group_mbid: "bfbed4d8-09a1-4222-a4a9-e10c07e1be62",
      release_group_primary_type: "Album",
      release_mbid: "33333333-3333-3333-3333-333333333333",
      release_name: "Collab Release",
      release_tags: [],
      listen_count: 0,
    };
    const releases: Array<FreshReleaseItem> = [collabRelease];
    const emptyTags: Array<string> = [];
    const emptyTypes: Array<string> = [];

    function FiltersHarness() {
      const [filteredList, setFilteredList] = React.useState<
        Array<FreshReleaseItem>
      >(releases);
      const releaseCardGridRef = React.createRef<HTMLDivElement>();
      return (
        <>
          <div data-testid="filtered-names">
            {filteredList.map((r) => r.release_name).join(",")}
          </div>
          <ReleaseFilters
            releaseTags={emptyTags}
            releaseTypes={emptyTypes}
            displaySettings={userDisplayFilters}
            releases={releases}
            filteredList={filteredList}
            setFilteredList={setFilteredList}
            toggleSettings={jest.fn()}
            releaseCardGridRef={releaseCardGridRef}
            pageType="sitewide"
          />
        </>
      );
    }

    renderWithProviders(<FiltersHarness />);

    await waitFor(() =>
      expect(screen.getByTestId("filtered-names").textContent).not.toContain(
        "Collab Release"
      )
    );
  });

  describe("saved filters", () => {
    const SITEWIDE_KEY = "lb_fresh_releases_filters_sitewide";
    const USER_KEY = "lb_fresh_releases_filters_user";
    let fetchSitewide: jest.Mock;
    let fetchUser: jest.Mock;

    // A new jotai store for each test, like after reloading the page
    const renderPage = () =>
      renderWithProviders(
        <JotaiProvider>
          <QueryClientProvider client={queryClient}>
            <FreshReleases />
          </QueryClientProvider>
        </JotaiProvider>,
        mountOptions.context
      );

    // The type filters only appear once the release data has loaded
    const waitForReleases = () => screen.findByLabelText("Album");

    beforeEach(() => {
      // Don't fetch cover art over the network for each release card
      jest
        .spyOn(utils, "getAlbumArtFromReleaseMBID")
        .mockResolvedValue(undefined);
      fetchSitewide = jest.fn().mockResolvedValue(sitewideData);
      fetchUser = jest.fn().mockResolvedValue(userData);
      mountOptions.context.APIService.fetchSitewideFreshReleases = fetchSitewide;
      mountOptions.context.APIService.fetchUserFreshReleases = fetchUser;
    });

    it("restores the saved filters and keeps them once releases have loaded", async () => {
      localStorage.setItem(
        USER_KEY,
        JSON.stringify({
          range: "month",
          checkedList: ["Album"],
          coverartOnly: true,
          showFutureReleases: false,
        })
      );
      renderPage();
      await waitFor(() =>
        expect(fetchUser).toHaveBeenLastCalledWith(
          "chinmaykunkikar",
          30,
          true,
          false,
          "release_date"
        )
      );
      // A type that isn't selected only shows up when the releases have loaded
      await screen.findByLabelText("Single");

      expect(screen.getByLabelText("Range:")).toHaveValue("month");
      expect(screen.getByLabelText("Album")).toBeChecked();
      expect(screen.getByLabelText("Single")).not.toBeChecked();
      expect(screen.getByLabelText("Only Releases with artwork")).toBeChecked();
      expect(screen.getByLabelText("Future")).not.toBeChecked();
      expect(screen.getByLabelText("Past")).toBeChecked();
    });

    it("keeps the other filters when a change loads new releases", async () => {
      renderPage();
      await userEvent.click(await waitForReleases());
      await userEvent.click(
        screen.getByLabelText("Only Releases with artwork")
      );
      await userEvent.click(screen.getByLabelText("Future"));

      await waitFor(() => expect(fetchUser).toHaveBeenCalledTimes(2));
      await screen.findByLabelText("Single");

      expect(screen.getByLabelText("Album")).toBeChecked();
      expect(screen.getByLabelText("Only Releases with artwork")).toBeChecked();
      expect(screen.getByLabelText("Future")).not.toBeChecked();
    });

    it("saves the filters of each tab separately", async () => {
      renderPage();
      await waitForReleases();
      await userEvent.click(screen.getByLabelText("Future"));
      await userEvent.selectOptions(
        screen.getByLabelText("Range:"),
        "three_months"
      );

      await userEvent.click(screen.getByTestId("sitewide-releases-pill"));
      await waitFor(() => expect(fetchSitewide).toHaveBeenCalled());
      await waitForReleases();
      expect(screen.getByLabelText("Future")).toBeChecked();
      expect(screen.getByLabelText("Range:")).toHaveValue("week");
      // Only switching tabs must not save anything
      expect(localStorage.getItem(SITEWIDE_KEY)).toBeNull();

      await userEvent.click(
        screen.getByLabelText("Only Releases with artwork")
      );
      await userEvent.click(screen.getByText("For You"));
      await waitForReleases();
      expect(screen.getByLabelText("Future")).not.toBeChecked();
      expect(screen.getByLabelText("Range:")).toHaveValue("three_months");
      expect(
        screen.getByLabelText("Only Releases with artwork")
      ).not.toBeChecked();

      expect(JSON.parse(localStorage.getItem(USER_KEY)!)).toMatchObject({
        range: "three_months",
        showFutureReleases: false,
        coverartOnly: false,
      });
      expect(JSON.parse(localStorage.getItem(SITEWIDE_KEY)!)).toMatchObject({
        range: "week",
        showFutureReleases: true,
        coverartOnly: true,
      });
    });

    it("lets users unselect a saved type that no release matches", async () => {
      localStorage.setItem(
        USER_KEY,
        JSON.stringify({ checkedList: ["Audio drama"] })
      );
      renderPage();
      await waitForReleases();

      const savedType = screen.getByLabelText("Audio drama");
      expect(savedType).toBeChecked();
      await userEvent.click(savedType);
      expect(screen.queryByLabelText("Audio drama")).not.toBeInTheDocument();
    });

    it("lets users remove saved tags when no release has tags", async () => {
      fetchUser.mockResolvedValue({
        payload: {
          ...userData.payload,
          releases: userData.payload.releases.map((release) => ({
            ...release,
            release_tags: [],
          })),
        },
      });
      localStorage.setItem(
        USER_KEY,
        JSON.stringify({
          releaseTagsCheckList: ["jazz"],
          releaseTagsExcludeCheckList: ["rock"],
        })
      );
      renderPage();
      await waitForReleases();
      expect(
        await screen.findByText(/^0.*releases match your filters/)
      ).toBeInTheDocument();

      // The remove icon is right after the name of the tag
      await userEvent.click(screen.getByText("jazz").nextElementSibling!);
      await waitFor(() =>
        expect(
          screen.queryByText(/^0.*releases match your filters/)
        ).not.toBeInTheDocument()
      );
      expect(screen.queryByText("jazz")).not.toBeInTheDocument();

      await userEvent.click(screen.getByText("rock").nextElementSibling!);
      expect(screen.queryByText("rock")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("Exclude:")).not.toBeInTheDocument();
    });

    it("resets the filters", async () => {
      localStorage.setItem(
        USER_KEY,
        JSON.stringify({
          range: "month",
          checkedList: ["Album"],
          showFutureReleases: false,
        })
      );
      renderPage();
      await waitForReleases();
      await userEvent.click(
        screen.getByRole("button", { name: "Reset filters" })
      );

      await screen.findByLabelText("Single");
      expect(screen.getByLabelText("Range:")).toHaveValue("week");
      expect(screen.getByLabelText("Album")).not.toBeChecked();
      expect(screen.getByLabelText("Future")).toBeChecked();
      expect(localStorage.getItem(USER_KEY)).toBeNull();
    });
  });
});
