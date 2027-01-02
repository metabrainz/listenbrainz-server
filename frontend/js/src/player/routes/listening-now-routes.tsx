import * as React from "react";
import { Outlet } from "react-router";
import type { RouteObject } from "react-router";
import RouteLoader from "../../utils/Loader";

const getPlayingNowRoutes = (): RouteObject[] => {
  const routes: RouteObject[] = [
    {
      path: "/",
      element: <Outlet />,
      children: [
        {
          path: "listening-now/",
          loader: async ({ request }) => {
            // A live update can arrive while this request is in flight.
            const requestedAt = performance.now();
            const { playingNow } = await RouteLoader({ request });
            return { playingNow, requestedAt };
          },
          lazy: {
            Component: async () => {
              return (await import("../../metadata-viewer/MetadataViewerPage"))
                .PlayingNowPageWrapper;
            },
          },
        },
      ],
    },
  ];
  return routes;
};

export default getPlayingNowRoutes;
