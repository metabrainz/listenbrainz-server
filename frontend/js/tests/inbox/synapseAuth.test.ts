import createSynapseAuth from "../../src/inbox/synapseAuth";

describe("createSynapseAuth", () => {
  it("sends the page's token, and no header without one", () => {
    let token: string | undefined = "abc";
    const auth = createSynapseAuth(
      () => token,
      async () => undefined
    );
    expect(auth.header()).toBe("Bearer abc");
    token = undefined;
    expect(auth.header()).toBeUndefined();
  });

  it("shares one refresh between requests that need it at once", async () => {
    let resolve: (token: string) => void = () => {};
    const refreshToken = jest.fn(
      () =>
        new Promise<string | undefined>((r) => {
          resolve = r;
        })
    );
    const auth = createSynapseAuth(() => "old", refreshToken);

    const refreshes = [auth.refresh(), auth.refresh(), auth.refresh()];
    resolve("new");

    expect(await Promise.all(refreshes)).toEqual([true, true, true]);
    expect(refreshToken).toHaveBeenCalledTimes(1);
    expect(auth.header()).toBe("Bearer new");
  });

  it("uses the refreshed token until the page has a newer one", async () => {
    let pageToken = "old";
    // A refresh that doesn't update the page's token.
    const auth = createSynapseAuth(
      () => pageToken,
      async () => "ours"
    );
    await auth.refresh();
    expect(auth.header()).toBe("Bearer ours");

    pageToken = "page-refreshed-it";
    expect(auth.header()).toBe("Bearer page-refreshed-it");
  });

  it("follows the page's token when the refresh updates it", async () => {
    let pageToken = "old";
    const auth = createSynapseAuth(
      () => pageToken,
      async () => {
        pageToken = "new";
        return "new";
      }
    );
    await auth.refresh();
    pageToken = "newer";
    expect(auth.header()).toBe("Bearer newer");
  });

  it("reports a failed refresh and keeps the old token", async () => {
    const auth = createSynapseAuth(
      () => "old",
      async () => undefined
    );
    expect(await auth.refresh()).toBe(false);
    expect(auth.header()).toBe("Bearer old");
  });
});
