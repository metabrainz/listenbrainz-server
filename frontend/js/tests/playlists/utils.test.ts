import {
  normalizePlaylistTags,
  syncPlaylistTags,
} from "../../src/playlists/utils";

function fakeApi({ failAdd = false } = {}) {
  const calls: string[] = [];
  return {
    calls,
    api: {
      addTags: async (tags: string[]) => {
        if (failAdd) {
          throw new Error("server error");
        }
        calls.push(`add ${tags.join(",")}`);
      },
      removeTag: async (tag: string) => {
        calls.push(`remove ${tag}`);
      },
    },
  };
}

describe("normalizePlaylistTags", () => {
  it("matches the server's rules", () => {
    expect(
      normalizePlaylistTags(["  Chill   Vibes ", "chill vibes", ""])
    ).toEqual(["chill vibes"]);
  });
});

describe("syncPlaylistTags", () => {
  it("removes a replaced tag before adding its replacement", async () => {
    const { api, calls } = fakeApi();

    await syncPlaylistTags(api, ["live", "rock"], ["live", "jazz"], () => {});

    expect(calls).toEqual(["remove rock", "add jazz"]);
  });

  it("retries only what a failed save did not store", async () => {
    let saved = ["live", "rock"];
    const next = ["live", "jazz"];
    const onSaved = (tags: string[]) => {
      saved = tags;
    };

    await expect(
      syncPlaylistTags(fakeApi({ failAdd: true }).api, saved, next, onSaved)
    ).rejects.toThrow("server error");
    expect(saved).toEqual(["live"]);

    const retry = fakeApi();
    await syncPlaylistTags(retry.api, saved, next, onSaved);
    expect(retry.calls).toEqual(["add jazz"]);
    expect(saved).toEqual(next);
  });
});
