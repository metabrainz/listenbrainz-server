import * as React from "react";

import { Link } from "react-router";
import { toast } from "react-toastify";
import { findKey, startCase } from "lodash";
import Select, { OptionProps, components } from "react-select";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faArrowRight,
  faQuestionCircle,
} from "@fortawesome/free-solid-svg-icons";
import GlobalAppContext from "../../utils/GlobalAppContext";
import {
  FlairEnum,
  Flair,
  FlairDisplayPreferenceEnum,
} from "../../utils/constants";
import type { FlairName, FlairDisplayPreference } from "../../utils/constants";
import Username from "../../common/Username";
import queryClient from "../../utils/QueryClient";
import useUserFlairs from "../../utils/FlairLoader";
import useAutoSave from "../../hooks/useAutoSave";
import Tooltip from "../../components/Tooltip";

function CustomOption(
  props: OptionProps<{ value: Flair; label: FlairName; username: string }>
) {
  const { label, data } = props;
  return (
    <components.Option {...props}>
      <div style={{ display: "flex", gap: "1em" }}>
        <span>{label}</span>
        <span style={{ marginLeft: "auto" }}>
          <FontAwesomeIcon icon={faArrowRight} />
        </span>
        <Username
          style={{ marginLeft: "auto" }}
          username={data.username}
          selectedFlair={data.value}
          hideLink
          elementType="a"
          ignoreDisplayPreference
        />
      </div>
    </components.Option>
  );
}

export default function FlairsSettings() {
  /* Cast enum keys to array so we can map them to select options */
  const flairNames = Object.keys(FlairEnum) as FlairName[];

  const globalContext = React.useContext(GlobalAppContext);
  const {
    currentUser,
    APIService,
    flair: currentFlair,
    flairDisplayPreference: currentDisplayPreference,
  } = globalContext;
  const { name } = currentUser;

  const [selectedFlair, setSelectedFlair] = React.useState<Flair>(
    currentFlair ?? FlairEnum.None
  );
  const [displayPreference, setDisplayPreference] = React.useState<
    FlairDisplayPreference
  >(currentDisplayPreference ?? FlairDisplayPreferenceEnum.All);

  const currentUnlockedFlair = useUserFlairs(name);
  // However we also hit the metabrainz nag-check endpoint to comfirm that
  // and get a number of days left
  const [flairUnlocked, setFlairUnlocked] = React.useState<boolean>(
    Boolean(currentUnlockedFlair)
  );
  const [unlockDaysLeft, setUnlockDaysLeft] = React.useState<number>(0);
  React.useEffect(() => {
    async function fetchNagStatus() {
      try {
        const response = await fetch(
          `https://metabrainz.org/donations/nag-check?editor=${name}`
        );
        const values = await response.text();
        // discard the "shouldNag" value
        const [_, daysLeft] = values.split(",");
        setUnlockDaysLeft(Math.max(Number(daysLeft), 0));
      } catch (error) {
        // eslint-disable-next-line no-console
        console.error("Could not fetch nag status:", error);
      }
    }
    fetchNagStatus();
  }, [name]);

  const displayPreferenceRef = React.useRef(displayPreference);
  displayPreferenceRef.current = displayPreference;

  const submitFlairPreferences = React.useCallback(
    async (newFlair: Flair) => {
      if (!currentUser?.auth_token) {
        toast.error("You must be logged in to update your preferences");
        return;
      }

      await APIService.submitFlairPreferences(
        currentUser.auth_token,
        newFlair,
        displayPreferenceRef.current
      );

      globalContext.flair = newFlair;
      queryClient.invalidateQueries({ queryKey: ["flair"] });
    },
    [APIService, currentUser?.auth_token, globalContext]
  );

  const { triggerAutoSave } = useAutoSave({
    delay: 3000,
    onSave: submitFlairPreferences,
  });

  const submitDisplayPreference = React.useCallback(
    async (newPreference: FlairDisplayPreference) => {
      if (!currentUser?.auth_token) {
        toast.error("You must be logged in to update your preferences");
        return;
      }

      await APIService.submitFlairPreferences(
        currentUser.auth_token,
        selectedFlair,
        newPreference
      );

      globalContext.flairDisplayPreference = newPreference;
      setDisplayPreference(newPreference);
      queryClient.invalidateQueries({ queryKey: ["flair"] });
    },
    [APIService, currentUser?.auth_token, globalContext, selectedFlair]
  );
  const flairTooltip = (
    <>
      Every $5 donation unlocks flairs for 1 month, with larger donations
      extending the duration.
      <br />
      Donations stack up, adding more months of unlocked flairs with each
      contribution.
    </>
  );

  return (
    <div className="mb-4 donation-flairs-settings">
      <div className="mb-4">
        <h3>Flair Settings</h3>
        <p>
          Unlock for a month or more by <Link to="/donate/">donating</Link>
          &nbsp;
          <Tooltip id="flair-tooltip" placement="bottom" tooltip={flairTooltip}>
            <span>
              <FontAwesomeIcon icon={faQuestionCircle} size="sm" />
            </span>
          </Tooltip>
          .<br />
          Some flairs are only visible on hover.
        </p>
        {flairUnlocked ? (
          <div className="alert alert-success">
            Your flair is unlocked for another{" "}
            <b>{Math.round(unlockDaysLeft)} days</b>.
          </div>
        ) : (
          <div className="alert alert-warning">
            Flairs are currently locked; you can choose a flair below but it
            will not be shown on the website until your next donation.{" "}
            <Tooltip
              id="flair-tooltip"
              placement="bottom"
              tooltip={flairTooltip}
            >
              <span>
                <FontAwesomeIcon icon={faQuestionCircle} size="sm" />
              </span>
            </Tooltip>
          </div>
        )}
        <p className="border-start bg-light border-info border-3 px-3 py-2 mb-3 fs-4">
          Changes are saved automatically.
        </p>
        <div
          className="flex flex-wrap"
          style={{ gap: "1em", alignItems: "center" }}
        >
          <div style={{ flexBasis: "300px", maxWidth: "400px" }}>
            <Select
              id="flairs"
              name="flairs"
              classNamePrefix="flair-select"
              isMulti={false}
              value={{
                value: selectedFlair,
                label: startCase(
                  findKey(FlairEnum, (k) => k === selectedFlair)
                ) as FlairName,
                username: name,
              }}
              onChange={(newSelection) => {
                const newFlair = newSelection?.value ?? FlairEnum.None;
                setSelectedFlair(newFlair);
                triggerAutoSave(newFlair);
              }}
              options={flairNames.map((flairName) => ({
                value: FlairEnum[flairName],
                label: startCase(flairName) as FlairName,
                username: name,
              }))}
              components={{ Option: CustomOption }}
            />
          </div>
          <div
            className="alert alert-info"
            style={{ flex: "0 200px", textAlign: "center", margin: 0 }}
          >
            Preview:&nbsp;
            <Username
              username={name}
              selectedFlair={selectedFlair}
              hideLink
              elementType="a"
              ignoreDisplayPreference
            />
          </div>
        </div>
      </div>

      <div className="mb-4">
        <h4>Flair display preferences</h4>
        <p>Control how flairs are displayed across the site.</p>
        <div className="form-check mb-2">
          <input
            className="form-check-input"
            type="radio"
            name="flair-display-preference"
            id="flair-display-all"
            value={FlairDisplayPreferenceEnum.All}
            checked={displayPreference === FlairDisplayPreferenceEnum.All}
            onChange={() =>
              submitDisplayPreference(FlairDisplayPreferenceEnum.All)
            }
          />
          <label className="form-check-label" htmlFor="flair-display-all">
            <b>Show all flairs</b> (Default) — display all flair animations and
            styles.
          </label>
        </div>
        <div className="form-check mb-2">
          <input
            className="form-check-input"
            type="radio"
            name="flair-display-preference"
            id="flair-display-no-animations"
            value={FlairDisplayPreferenceEnum.NoAnimations}
            checked={
              displayPreference === FlairDisplayPreferenceEnum.NoAnimations
            }
            onChange={() =>
              submitDisplayPreference(FlairDisplayPreferenceEnum.NoAnimations)
            }
          />
          <label
            className="form-check-label"
            htmlFor="flair-display-no-animations"
          >
            <b>Disable animations</b> — display flair styling without motion or
            animations.
          </label>
        </div>
        <div className="form-check mb-2">
          <input
            className="form-check-input"
            type="radio"
            name="flair-display-preference"
            id="flair-display-disabled"
            value={FlairDisplayPreferenceEnum.Disabled}
            checked={displayPreference === FlairDisplayPreferenceEnum.Disabled}
            onChange={() =>
              submitDisplayPreference(FlairDisplayPreferenceEnum.Disabled)
            }
          />
          <label className="form-check-label" htmlFor="flair-display-disabled">
            <b>Hide all flairs</b> — display all usernames as normal plain text.
          </label>
        </div>
      </div>
    </div>
  );
}
