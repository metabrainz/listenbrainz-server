import React, { ComponentProps } from "react";
import { RouterProvider, createMemoryRouter } from "react-router";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import UserPlaylists, {
  SortOption,
  UserPlaylistsWrapper,
} from "../../../src/user/playlists/Playlists";
import APIService from "../../../src/utils/APIService";
import { PlaylistType } from "../../../src/playlists/utils";
import PlaylistView from "../../../src/user/playlists/playlistView.d";
import { renderWithProviders } from "../../test-utils/rtl-test-utils";
import userPlaylistsMock from "../../__mocks__/userPlaylistsProps.json";

type UserPlaylistsComponentProps = ComponentProps<typeof UserPlaylists>;

jest.unmock("react-toastify");

const user = userEvent.setup();
const USER_NAME = "Coder";

const { loaderPlaylists, searchResults } = userPlaylistsMock;

const mockFn = jest.fn;

const createProps = (
  overrides: Partial<UserPlaylistsComponentProps> = {}
): UserPlaylistsComponentProps => ({
  playlists: loaderPlaylists as JSPFObject[],
  user: { id: 1, name: USER_NAME },
  playlistCount: loaderPlaylists.length,
  pageCount: 1,
  page: 1,
  playlistType: PlaylistType.playlists,
  searchQuery: "",
  urlSort: SortOption.RELEVANCE,
  isLoading: false,
  handleClickPrevious: mockFn(),
  handleClickNext: mockFn(),
  handleSetPlaylistType: mockFn(),
  onSearchSubmit: mockFn(),
  onSortChangeDuringSearch: mockFn(),
  initialView: PlaylistView.GRID,
  setPersistentView: mockFn(),
  initialSort: SortOption.DATE_CREATED,
  setPersistentSort: mockFn(),
  activeTags: [],
  setActiveTags: mockFn(),
  ...overrides,
});

const renderPlaylists = (
  overrides: Partial<UserPlaylistsComponentProps> = {}
) => {
  const props = createProps(overrides);
  renderWithProviders(
    <UserPlaylists {...props} />,
    {
      currentUser: {
        id: 1,
        name: USER_NAME,
        auth_token: "token",
      },
    },
    {},
    true
  );
  return props;
};

const getSearchInput = () =>
  screen.getByPlaceholderText("Search playlists") as HTMLInputElement;

const submitSearch = async () => {
  await user.click(
    screen.getByRole("button", {
      name: /search playlists/i,
    })
  );
};

describe("UserPlaylists search", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("calls onSearchSubmit with the trimmed query on valid submit", async () => {
    const onSearchSubmit = jest.fn();
    renderPlaylists({ onSearchSubmit });

    await user.type(getSearchInput(), "  test  ");
    await submitSearch();

    expect(onSearchSubmit).toHaveBeenCalledWith("test");
  });

  it("calls onSearchSubmit with a short query so the wrapper can clear search params", async () => {
    const onSearchSubmit = jest.fn();
    renderPlaylists({ onSearchSubmit });

    await user.type(getSearchInput(), "ab");
    await submitSearch();

    expect(onSearchSubmit).toHaveBeenCalledWith("ab");
  });

  it("shows browse empty message when there are no playlists", () => {
    renderPlaylists({ playlists: [], playlistCount: 0 });

    expect(
      screen.getByText("No playlists to show yet. Come back later !")
    ).toBeInTheDocument();
  });

  it("shows search empty message when search is active and there are no results", () => {
    renderPlaylists({
      playlists: [],
      playlistCount: 0,
      searchQuery: "missing",
    });

    expect(
      screen.getByText('No playlists match "missing"')
    ).toBeInTheDocument();
  });

  it("calls onSearchSubmit with an empty string when the input is cleared during search", async () => {
    const onSearchSubmit = jest.fn();
    renderPlaylists({
      onSearchSubmit,
      searchQuery: "test",
      playlists: searchResults as JSPFObject[],
    });

    await user.clear(getSearchInput());

    expect(onSearchSubmit).toHaveBeenCalledWith("");
  });

  it("shows a loading message while loader navigation is in progress", () => {
    renderPlaylists({ isLoading: true, searchQuery: "test" });

    expect(screen.getByText("Loading search results...")).toBeInTheDocument();
    expect(screen.queryByText("Alpha Playlist")).not.toBeInTheDocument();
  });

  it("shows browse loading message when not searching", () => {
    renderPlaylists({ isLoading: true });

    expect(screen.getByText("Loading playlists...")).toBeInTheDocument();
  });

  it("calls onSortChangeDuringSearch when sort changes during an active search", async () => {
    const onSortChangeDuringSearch = jest.fn();
    renderPlaylists({
      onSortChangeDuringSearch,
      searchQuery: "test",
      playlists: searchResults as JSPFObject[],
    });

    await user.selectOptions(
      screen.getByLabelText("Sort by:"),
      SortOption.TITLE
    );

    expect(onSortChangeDuringSearch).toHaveBeenCalledWith(SortOption.TITLE);
  });
});

describe("UserPlaylistsWrapper tag filter", () => {
  it("keeps a tag containing a comma as one tag and sends each tag as its own parameter", async () => {
    const router = createMemoryRouter(
      [
        {
          path: "/user/:username/playlists/",
          element: <UserPlaylistsWrapper />,
          loader: () => ({
            playlists: loaderPlaylists,
            user: { id: 1, name: USER_NAME },
            playlistCount: loaderPlaylists.length,
            pageCount: 1,
          }),
        },
      ],
      { initialEntries: [`/user/${USER_NAME}/playlists/?tag=rock%2Cjazz`] }
    );
    const apiService = new APIService("");
    apiService.getUserPlaylistTags = jest.fn().mockResolvedValue({
      tags: [
        { tag: "live", count: 1 },
        { tag: "rock,jazz", count: 1 },
      ],
    });
    renderWithProviders(
      <RouterProvider router={router} />,
      {
        APIService: apiService,
        currentUser: { id: 1, name: USER_NAME, auth_token: "token" },
      },
      {},
      false
    );

    expect(
      await screen.findByLabelText("rock,jazz", { exact: false })
    ).toBeChecked();

    await user.click(screen.getByLabelText("live", { exact: false }));

    await waitFor(() =>
      expect(
        new URLSearchParams(router.state.location.search).getAll("tag")
      ).toEqual(["rock,jazz", "live"])
    );
  });
});

describe("UserPlaylistsWrapper tag filter while loading", () => {
  it("ticks tags as soon as they are clicked, before the new playlists arrive", async () => {
    let releaseLoad: () => void = () => {};
    let loads = 0;
    const loaderData = {
      playlists: loaderPlaylists,
      user: { id: 1, name: USER_NAME },
      playlistCount: loaderPlaylists.length,
      pageCount: 1,
    };
    const router = createMemoryRouter(
      [
        {
          path: "/user/:username/playlists/",
          element: <UserPlaylistsWrapper />,
          loader: () => {
            loads += 1;
            if (loads === 1) {
              return loaderData;
            }
            return new Promise((resolve) => {
              releaseLoad = () => resolve(loaderData);
            });
          },
        },
      ],
      { initialEntries: [`/user/${USER_NAME}/playlists/`] }
    );
    const apiService = new APIService("");
    apiService.getUserPlaylistTags = jest.fn().mockResolvedValue({
      tags: [
        { tag: "live", count: 1 },
        { tag: "rock", count: 1 },
      ],
    });
    renderWithProviders(
      <RouterProvider router={router} />,
      {
        APIService: apiService,
        currentUser: { id: 1, name: USER_NAME, auth_token: "token" },
      },
      {},
      false
    );

    await user.click(await screen.findByLabelText("live", { exact: false }));
    expect(router.state.navigation.state).toBe("loading");
    expect(screen.getByLabelText("live", { exact: false })).toBeChecked();

    await user.click(screen.getByLabelText("rock", { exact: false }));
    expect(screen.getByLabelText("live", { exact: false })).toBeChecked();
    expect(screen.getByLabelText("rock", { exact: false })).toBeChecked();

    releaseLoad();
    await waitFor(() =>
      expect(
        new URLSearchParams(router.state.location.search).getAll("tag")
      ).toEqual(["live", "rock"])
    );
  });
});

describe("UserPlaylists search state", () => {
  const mountWithProps = (props: UserPlaylistsComponentProps) => {
    const { rerender } = renderWithProviders(
      <UserPlaylists {...props} />,
      { currentUser: { id: 1, name: USER_NAME, auth_token: "token" } },
      {},
      true
    );
    return (next: UserPlaylistsComponentProps) =>
      rerender(<UserPlaylists {...next} />);
  };
  const searchTitles = () =>
    screen.getAllByText(/ Search$/).map((el) => el.textContent);

  it("keeps the search and the server's order when switching tabs during a search", () => {
    const props = createProps({
      playlists: searchResults as JSPFObject[],
      searchQuery: "search",
      initialSort: SortOption.TITLE,
    });
    const updateProps = mountWithProps(props);
    expect(searchTitles()).toEqual(["Zebra Search", "Alpha Search"]);

    updateProps({
      ...props,
      playlists: [...(searchResults as JSPFObject[])],
      playlistType: PlaylistType.collaborations,
    });

    expect(getSearchInput().value).toBe("search");
    expect(searchTitles()).toEqual(["Zebra Search", "Alpha Search"]);
    expect(props.setPersistentSort).not.toHaveBeenCalled();
  });

  it("does not save the search sort as the browse sort when the search is cleared", () => {
    const props = createProps({
      playlists: searchResults as JSPFObject[],
      searchQuery: "search",
      urlSort: SortOption.RELEVANCE,
      initialSort: SortOption.TITLE,
    });
    const updateProps = mountWithProps(props);

    updateProps({
      ...props,
      playlists: loaderPlaylists as JSPFObject[],
      searchQuery: "",
    });

    expect(props.setPersistentSort).not.toHaveBeenCalledWith(
      SortOption.RELEVANCE
    );
    expect(props.setPersistentSort).toHaveBeenLastCalledWith(SortOption.TITLE);
  });
});
