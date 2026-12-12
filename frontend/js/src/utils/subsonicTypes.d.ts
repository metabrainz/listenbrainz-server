declare type SubsonicUser = {
  md5_auth_token?: string;
  instance_url: string;
  salt?: string;
  username: string;
};

declare type SubsonicTrack = {
  id: string;
  title: string;
  artist: string;
  album: string;
  albumId: string;
  duration: number;
};

declare type SubsonicAuthParams = {
  u: string; // username
  t: string; // token (MD5 hash)
  s: string; // salt
  v: string; // version
  c: string; // client
  f: string; // format
};
