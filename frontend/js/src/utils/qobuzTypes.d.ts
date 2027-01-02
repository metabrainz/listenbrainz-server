declare type QobuzUser = {
  connected?: boolean;
};

declare type QobuzTrack = {
  id: number;
  title: string;
  artist: string;
  album: string;
  album_id?: string;
  duration?: number;
  isrc?: string;
  image?: string;
};

declare type QobuzStream = {
  url: string;
  mime_type?: string;
  duration?: number;
  format_id?: number;
};
