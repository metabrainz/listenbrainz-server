declare type NavidromeUser = SubsonicUser;

declare type NavidromeTrack = SubsonicTrack;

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

declare type NavidromeAuthParams = SubsonicAuthParams;

declare type NavidromeResponse<T> = {
  "subsonic-response": {
    status: "ok" | "failed";
    version: string;
    type: string;
    serverVersion: string;
    openSubsonic: boolean;
  } & T;
};
