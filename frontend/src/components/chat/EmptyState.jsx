import { Button, Tile } from "../ui/Controls";
import { runtimeLabel } from "../../catalog";
import { runtimeBrand } from "../../brands";
import { BrandTile } from "../ui/Brand";

const SUGGESTIONS = [
  { icon: "search", color: "var(--blue)", title: "Explore this project", sub: "Map the code and how it fits together", prompt: "Explore this project and explain how it fits together." },
  { icon: "ant", color: "var(--red)", title: "Find a bug", sub: "Track down a failing case", prompt: "Find the bug behind the failing tests." },
  { icon: "hammer_fill", color: "var(--orange)", title: "Build a feature", sub: "Plan it first, then write it", prompt: "Plan and build a new feature: " },
  { icon: "checkmark_shield_fill", color: "var(--green)", title: "Review changes", sub: "Check the latest diff for problems", prompt: "Review my uncommitted changes." },
];

export default function EmptyState({ onPick, onboarding }) {
  return (
    <div className="empty">
      <i className="big-mark" aria-hidden="true" />
      <div className="bismillah" lang="ar" dir="rtl">بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ</div>
      <h1>How can I help?</h1>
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
      <div className="suggest">
        {SUGGESTIONS.map(item => (
          <button key={item.title} type="button" className="card" onClick={() => onPick(item.prompt)}>
            <Tile icon={item.icon} color={item.color} />
            <div><b>{item.title}</b><span className="sub">{item.sub}</span></div>
          </button>
        ))}
      </div>
    </div>
  );
}
