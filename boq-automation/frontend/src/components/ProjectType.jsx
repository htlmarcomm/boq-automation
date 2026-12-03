export const PROJECT_TYPES = ["HVAC", "MEP"];

/* HVAC or MEP: chosen before a BOQ is uploaded. Mapping is the same for both. */
export default function ProjectType({ value, onChange, disabled }) {
  return (
    <fieldset disabled={disabled}>
      <legend className="label">Project type<span className="text-rose-600">*</span></legend>
      <div className="flex gap-2">
        {PROJECT_TYPES.map((t) => (
          <label key={t} className={`flex cursor-pointer items-center gap-2 rounded-lg border px-4 py-2 text-sm font-medium ${value === t ? "border-ink bg-ink text-white" : "border-slate-200 text-slate-700 hover:border-slate-400"}`}>
            <input type="radio" name="project-type" value={t} className="sr-only" checked={value === t} onChange={() => onChange(t)} />
            {t}
          </label>
        ))}
      </div>
      {!value && <p className="mt-1.5 text-[13px] text-slate-500">Select HVAC or MEP to upload a BOQ.</p>}
    </fieldset>
  );
}
