declare type NavidromeUser = {
  md5_auth_token?: string;
  instance_url: string;
  salt?: string;
  // OpenSubsonic API key, set instead of md5_auth_token and salt
  // when the user connected with an API key
  api_key?: string;
  auth_method?: "password" | "api_key";
  username: string;
};

declare type NavidromeTrack = {
  id: string;
  title: string;
  artist: string;
  album: string;
  albumId: string;
  duration: number;
};

declare type NavidromeAlbum = {
  id: string;
  name: string;
  artist: string;
  artistId: string;
  coverArt?: string;
  songCount: number;
  duration: number;
  playCount: number;
  created: string;
  starred?: string;
  year?: number;
  genre?: string;
};

declare type NavidromeArtist = {
  id: string;
  name: string;
  coverArt?: string;
  albumCount: number;
  starred?: string;
};

declare type NavidromePlaylist = {
  id: string;
  name: string;
  comment?: string;
  owner: string;
  public: boolean;
  songCount: number;
  duration: number;
  created: string;
  changed: string;
  coverArt?: string;
  allowedUser?: string[];
  entry?: NavidromeTrack[];
};

declare type NavidromeSearchResult = {
  artist?: NavidromeArtist[];
  album?: NavidromeAlbum[];
  song?: NavidromeTrack[];
};

type NavidromeCommonParams = {
  v: string; // version
  c: string; // client
  f: string; // format
};

declare type NavidromeAuthParams =
  | (NavidromeCommonParams & {
      u: string; // username
      t: string; // token (MD5 hash)
      s: string; // salt
    })
  | (NavidromeCommonParams & {
      // OpenSubsonic API key, sent without u, t and s
      // https://opensubsonic.github.io/docs/extensions/apikeyauth/
      apiKey: string;
    });

declare type NavidromeResponse<T> = {
  "subsonic-response": {
    status: "ok" | "failed";
    version: string;
    type: string;
    serverVersion: string;
    openSubsonic: boolean;
  } & T;
};
