export const BANDCAMP_SUBSONIC_URL = "https://bandcamp.com/api/subsonic";

export type BandcampUser = {
  username?: string;
  md5_auth_token?: string;
  salt?: string;
};

export type BandcampTrack = SubsonicTrack & { coverArt?: string };

export function hasBandcampCredentials(user?: BandcampUser): boolean {
  return Boolean(user?.username && user.md5_auth_token && user.salt);
}

export function bandcampURL(
  method: string,
  user: BandcampUser,
  params: Record<string, string> = {}
): string {
  if (!hasBandcampCredentials(user)) {
    throw new Error("Bandcamp is not connected.");
  }
  const query = new URLSearchParams({
    ...params,
    u: user.username!,
    t: user.md5_auth_token!,
    s: user.salt!,
    v: "1.16.1",
    c: "listenbrainz",
    f: "json",
  });
  return `${BANDCAMP_SUBSONIC_URL}/rest/${method}.view?${query}`;
}

// Bandcamp does not allow browser JavaScript to read its API responses.
// Search uses the signed-in user's stored connection through ListenBrainz;
// audio and artwork continue to load directly from Bandcamp.
async function requestBandcampSearch(
  query: string,
  signal: AbortSignal
): Promise<BandcampTrack[]> {
  const response = await fetch("/settings/music-services/bandcamp/search/", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query }),
    signal,
  });
  if (!response.ok) {
    throw Object.assign(
      new Error(
        response.status === 401
          ? "Please reconnect Bandcamp."
          : "Bandcamp search failed."
      ),
      { status: response.status }
    );
  }
  const result = await response.json();
  if (!Array.isArray(result.songs)) {
    throw new Error("Bandcamp returned an invalid search response.");
  }
  return result.songs;
}

export async function searchBandcampTrack(
  title: string,
  artist: string,
  signal: AbortSignal
): Promise<BandcampTrack | null> {
  const normalize = (value: string) =>
    value.normalize("NFKC").trim().toLowerCase();
  const findMatch = (tracks: BandcampTrack[]) =>
    tracks.find(
      (track) =>
        track.id &&
        typeof track.title === "string" &&
        typeof track.artist === "string" &&
        normalize(track.title) === normalize(title) &&
        normalize(track.artist) === normalize(artist)
    ) ?? null;
  const tracks = await requestBandcampSearch(`${title} ${artist}`, signal);
  const match = findMatch(tracks);
  if (match) return match;
  return findMatch(await requestBandcampSearch(title, signal));
}
