import { useState } from "react";
import { ENGINE_TENANTS } from "../lib/engines";

const CUSTOM = "__custom__";

/**
 * Project (engine tag) picker: the ten FY26 H2 portfolio projects by number
 * and official name, "no project", or an escape-hatch custom slug for tenants
 * that don't exist yet. Emits the canonical registry slug (or "" for none).
 */
export function EngineSelect({
  value,
  onChange,
}: {
  value: string;
  onChange: (slug: string) => void;
}) {
  const isKnown = value === "" || ENGINE_TENANTS.some((t) => t.slug === value);
  const [customMode, setCustomMode] = useState(false);
  const showCustom = customMode || !isKnown;

  return (
    <div className="flex flex-col gap-1">
      <select
        className="input w-full"
        value={showCustom ? CUSTOM : value}
        onChange={(e) => {
          const v = e.target.value;
          if (v === CUSTOM) {
            setCustomMode(true);
            return;
          }
          setCustomMode(false);
          onChange(v);
        }}
      >
        <option value="">— no project —</option>
        {ENGINE_TENANTS.map((t) => (
          <option key={t.slug} value={t.slug}>
            P{t.num} — {t.full}
          </option>
        ))}
        <option value={CUSTOM}>Custom slug…</option>
      </select>
      {showCustom && (
        <input
          className="input w-full font-mono text-xs"
          placeholder="custom-engine-slug (lowercase, a-z 0-9 _ -)"
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      )}
    </div>
  );
}
