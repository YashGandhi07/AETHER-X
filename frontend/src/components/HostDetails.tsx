import { formatBytes } from "@/lib/format";
import type { EngineBuild, Host } from "@/lib/types";

const orUnknown = (value: string | number | null | undefined) =>
  value === null || value === undefined ? <span className="faint">Not reported</span> : value;

export function HostDetails({ host }: { host: Host }) {
  return (
    <dl className="details">
      <dt>CPU</dt>
      <dd>{orUnknown(host.cpu_model)}</dd>
      <dt>Cores</dt>
      <dd>
        {orUnknown(host.physical_cpus)} physical, {orUnknown(host.logical_cpus)} logical
        {host.core_types.length > 0 && (
          <> ({host.core_types.map((c) => `${c.physical_cpus ?? "?"} ${c.name}`).join(", ")})</>
        )}
      </dd>
      <dt>Memory</dt>
      <dd>{host.memory_bytes === null ? orUnknown(null) : formatBytes(host.memory_bytes)}</dd>
      <dt>OS</dt>
      <dd>
        {host.os_family} {host.os_version ?? ""}
        {host.os_build ? ` (${host.os_build})` : ""}
      </dd>
      <dt>Kernel</dt>
      <dd>{orUnknown(host.kernel_release)}</dd>
      <dt>Architecture</dt>
      <dd>
        {host.architecture}
        {host.process_translated ? " (Rosetta 2 translated)" : ""}
      </dd>
      <dt>Cache line</dt>
      <dd>{host.cache_line_bytes === null ? orUnknown(null) : `${host.cache_line_bytes} bytes`}</dd>
    </dl>
  );
}

export function BuildDetails({ build }: { build: EngineBuild }) {
  return (
    <dl className="details">
      <dt>Compiler</dt>
      <dd>{build.compiler_id} {build.compiler_version}</dd>
      <dt>Standard</dt>
      <dd>{build.cxx_standard}</dd>
      <dt>Build type</dt>
      <dd>{build.build_type}</dd>
      <dt>Flags</dt>
      <dd>{build.cmake_cxx_flags ? <code>{build.cmake_cxx_flags}</code> : orUnknown(null)}</dd>
      <dt>Assertions</dt>
      <dd>{build.assertions_enabled ? "Enabled" : "Disabled"}</dd>
    </dl>
  );
}
