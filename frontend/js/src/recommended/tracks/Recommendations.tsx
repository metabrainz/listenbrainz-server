/* eslint-disable jsx-a11y/anchor-is-valid,camelcase */

import * as React from "react";

import { get, isInteger } from "lodash";
import { toast } from "react-toastify";
import { useLocation, useParams, useSearchParams } from "react-router";

import { Helmet } from "react-helmet";
import { useQuery } from "@tanstack/react-query";
import { useSetAtom } from "jotai";
import GlobalAppContext from "../../utils/GlobalAppContext";
import {
  fullLocalizedDateFromTimestampOrISODate,
  getArtistName,
  getObjectForURLSearchParams,
  getRecordingMBID,
  getTrackName,
  preciseTimestamp,
} from "../../utils/utils";
import ListenCard from "../../common/listens/ListenCard";
import RecommendationFeedbackComponent from "../../common/listens/RecommendationFeedbackComponent";
import { ToastMsg } from "../../notifications/Notifications";
import { RouteQuery } from "../../utils/Loader";
import Pagination from "../../common/Pagination";
import { setAmbientQueueAtom } from "../../common/brainzplayer/BrainzPlayerAtoms";

export type RecommendationsProps = {
  recommendations?: Array<Recommendation>;
  user?: ListenBrainzUser;
  errorMsg?: string;
  lastUpdated?: string;
};

type RecommendationsLoaderData = RecommendationsProps;

export interface RecommendationsState {
  currentRecommendation?: Recommendation;
  recommendations: Array<Recommendation>;
  loading: boolean;
  currRecPage?: number;
  totalRecPages: number;
  recommendationFeedbackMap: RecommendationFeedbackMap;
}

export default function Recommendations() {
  const expectedRecommendationsPerPage = 25;

  // Context
  const { APIService, currentUser } = React.useContext(GlobalAppContext);
  const setAmbientQueue = useSetAtom(setAmbientQueueAtom);

  // Loader Data
  const location = useLocation();
  const params = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { page: pageParam, ...otherSearchParams } = getObjectForURLSearchParams(
    searchParams
  );
  const { data: props } = useQuery<RecommendationsLoaderData>(
    RouteQuery(["recommendation", params], location.pathname)
  );

  const { recommendations: recommendationProps, errorMsg, user, lastUpdated } =
    props || {};

  // State
  const [
    recommendationFeedbackMap,
    setRecommendationFeedbackMap,
  ] = React.useState<RecommendationFeedbackMap>({});

  // Ref
  const recommendationsTableRef = React.useRef<HTMLDivElement>(null);
  const totalRecPages = recommendationProps
    ? Math.ceil(recommendationProps.length / expectedRecommendationsPerPage)
    : 0;

  const parsedPage = parseInt(pageParam, 10);
  const currRecPage = Number.isNaN(parsedPage)
    ? 1
    : Math.min(Math.max(parsedPage, 1), Math.max(totalRecPages, 1));

  const recommendations = React.useMemo(
    () =>
      recommendationProps?.slice(
        (currRecPage - 1) * expectedRecommendationsPerPage,
        currRecPage * expectedRecommendationsPerPage
      ) ?? [],
    [recommendationProps, currRecPage]
  );

  // Functions
  const getFeedback = async () => {
    const recordings: string[] = [];

    if (recommendations && recommendations.length > 0 && user?.name) {
      recommendations.forEach((recommendation) => {
        const recordingMbid = getRecordingMBID(recommendation);
        if (recordingMbid) {
          recordings.push(recordingMbid);
        }
      });
      try {
        const data = await APIService.getFeedbackForUserForRecommendations(
          user?.name,
          recordings.join(",")
        );
        return data.feedback;
      } catch (error) {
        toast.error(
          <ToastMsg
            title="We could not load love/hate feedback"
            message={typeof error === "object" ? error.message : error}
          />,
          { toastId: "load-feedback-error" }
        );
      }
    }
    return [];
  };

  const loadFeedback = async () => {
    const feedback = await getFeedback();
    if (!feedback) {
      return;
    }
    const newRecommendationFeedbackMap: RecommendationFeedbackMap = {};
    feedback.forEach((fb: RecommendationFeedbackResponse) => {
      newRecommendationFeedbackMap[fb.recording_mbid] = fb.rating;
    });
    setRecommendationFeedbackMap(newRecommendationFeedbackMap);
  };

  const updateFeedback = (
    recordingMbid: string,
    rating: ListenFeedBack | RecommendationFeedBack | null
  ) => {
    setRecommendationFeedbackMap((state) => ({
      ...state,
      [recordingMbid]: rating as RecommendationFeedBack,
    }));
  };

  const getFeedbackForRecordingMbid = (
    recordingMbid?: string | null
  ): RecommendationFeedBack | null => {
    return recordingMbid
      ? get(recommendationFeedbackMap, recordingMbid, null)
      : null;
  };

  const goToPage = (page: number) => {
    setSearchParams({ ...otherSearchParams, page: String(page) });
    recommendationsTableRef.current?.scrollIntoView({ behavior: "smooth" });
  };

  const handleClickPrevious = () => {
    if (currRecPage > 1) {
      goToPage(currRecPage - 1);
    }
  };

  const handleClickNext = () => {
    if (currRecPage < totalRecPages) {
      goToPage(currRecPage + 1);
    }
  };

  // Effects
  React.useEffect(() => {
    if (currentUser?.name === user?.name) {
      loadFeedback();
    }
  }, [currentUser, recommendations]);

  React.useEffect(() => {
    setAmbientQueue(recommendations);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recommendations]);

  return (
    <div role="main" data-testid="recommendations">
      <Helmet>
        <title>{`User - ${user?.name}`}</title>
      </Helmet>
      {errorMsg ? (
        <div>
          <h2>Error</h2>
          <p>{errorMsg}</p>
        </div>
      ) : (
        <>
          <div
            style={{
              marginTop: "20px",
            }}
          >
            <p>
              Your raw tracks playlist was last updated on <b>{lastUpdated}</b>.
            </p>
          </div>
          <div className="row">
            <div className="col-md-8">
              <div>
                <div
                  id="recommendations"
                  data-testid="recommendations-table"
                  ref={recommendationsTableRef}
                >
                  {recommendations.map((recommendation) => {
                    const recordingMBID = getRecordingMBID(recommendation);
                    const recommendationFeedbackComponent = (
                      <RecommendationFeedbackComponent
                        updateFeedbackCallback={updateFeedback}
                        listen={recommendation}
                        currentFeedback={getFeedbackForRecordingMbid(
                          recordingMBID
                        )}
                      />
                    );
                    // Backwards compatible support for various timestamp property names
                    let discoveryTimestamp: string | number | undefined | null =
                      recommendation.latest_listened_at;
                    if (!discoveryTimestamp) {
                      discoveryTimestamp = recommendation.listened_at_iso;
                    }
                    if (
                      !discoveryTimestamp &&
                      isInteger(recommendation.listened_at)
                    ) {
                      // Transfrom unix timestamp in JS milliseconds timestamp
                      discoveryTimestamp = recommendation.listened_at * 1000;
                    }
                    const customTimestamp = discoveryTimestamp ? (
                      <span
                        className="listen-time"
                        title={fullLocalizedDateFromTimestampOrISODate(
                          discoveryTimestamp
                        )}
                      >
                        Last listened at
                        <br />
                        {preciseTimestamp(discoveryTimestamp)}
                      </span>
                    ) : (
                      <span className="listen-time">Not listened to yet</span>
                    );
                    return (
                      <ListenCard
                        key={`${getTrackName(recommendation)}-${getArtistName(
                          recommendation
                        )}`}
                        customTimestamp={customTimestamp}
                        showTimestamp
                        showUsername={false}
                        feedbackComponent={recommendationFeedbackComponent}
                        listen={recommendation}
                      />
                    );
                  })}
                </div>
                <Pagination
                  currentPageNo={currRecPage}
                  totalPageCount={totalRecPages}
                  handleClickPrevious={handleClickPrevious}
                  handleClickNext={handleClickNext}
                />
              </div>

              <br />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
