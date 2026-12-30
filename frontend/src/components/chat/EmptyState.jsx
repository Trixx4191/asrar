import Icon from "../Icon";
import { Button } from "../ui/Controls";
import { runtimeLabel } from "../../catalog";
import { runtimeBrand } from "../../brands";
import { BrandTile } from "../ui/Brand";

const SUGGESTIONS = [
  { icon: "search", title: "Explore this project", sub: "Map the code and how it fits together", prompt: "Explore this project and explain how it fits together." },
  { icon: "ant", title: "Find a bug", sub: "Track down a failing case", prompt: "Find the bug behind the failing tests." },
  { icon: "hammer", title: "Build a feature", sub: "Plan it first, then write it", prompt: "Plan and build a new feature: " },
  { icon: "checkmark_shield", title: "Review changes", sub: "Check the latest diff for problems", prompt: "Review my uncommitted changes." },
];

// An empty chat: the bismillah, the user's name (or a plain question when
// none is set), the message box (children), then a few prompts to start from.
export default function EmptyState({ onPick, onboarding, userName, children }) {
  return (
    <div className="empty">
      <div className="bismillah" lang="ar" dir="rtl">بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ</div>
      <h1 className={userName ? "user-name" : undefined}>{userName || "How can I help?"}</h1>
      {onboarding && (
        <div className="onboard">
          {runtimeBrand(onboarding.runtime) && <BrandTile brand={runtimeBrand(onboarding.runtime)} className="onboard-tile" />}
          <div className="txt">
            <b>Choose how to work</b>
            <small>Sign in to {runtimeLabel(onboarding.runtime)} to use your subscription, or use API models with keys from your .env file.</small>
          </div>
          <div className="onboard-actions">
            <Button variant="gray" onClick={onboarding.onConnect}>Connect {runtimeLabel(onboarding.runtime)}</Button>
            <Button onClick={onboarding.onUseApi}>Use API models</Button>
          </div>
        </div>
      )}
      <div className="empty-box">{children}</div>
      <div className="suggest">
        {SUGGESTIONS.map(item => (
          <button key={item.title} type="button" className="suggest-row" title={item.sub} onClick={() => onPick(item.prompt)}>
            <Icon name={item.icon} /><span>{item.title}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
