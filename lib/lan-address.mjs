const VIRTUAL_INTERFACE_PATTERNS = [
  /^lo$/i,
  /^docker\d*$/i,
  /^podman\d*$/i,
  /^br-[0-9a-f]{6,}$/i,
  /^br\d*$/i,
  /^veth/i,
  /^virbr\d*$/i,
  /^tun\d*$/i,
  /^tap\d*$/i,
  /^wg\d*$/i,
  /^tailscale\d*$/i,
  /^zt[a-z0-9]+$/i,
  /^vmnet\d*$/i,
  /^vboxnet\d*$/i,
  /^cni[0-9a-z_-]*$/i,
  /^flannel[0-9a-z_-]*$/i,
  /^cali[0-9a-z_-]*$/i,
];

export function isVirtualInterface(name) {
  const normalized = String(name ?? "").split("@")[0];
  return VIRTUAL_INTERFACE_PATTERNS.some((pattern) => pattern.test(normalized));
}

function isUsableAddress(entry) {
  const address = String(entry.address ?? "");
  if (!/^\d{1,3}(?:\.\d{1,3}){3}$/.test(address)) return false;
  const octets = address.split(".").map(Number);
  if (octets.some((octet) => octet < 0 || octet > 255)) return false;
  if (octets[0] === 0 || octets[0] === 127 || (octets[0] === 169 && octets[1] === 254) || octets[0] >= 224) return false;
  if (entry.active === false) return false;
  return true;
}

function rankInterface(entry, route) {
  const name = String(entry.name ?? "").split("@")[0];
  const virtual = isVirtualInterface(name);
  const isRouteInterface = route?.iface === name;
  const isRouteAddress = route?.src === entry.address;

  if (virtual) return 100;
  if (entry.wireless && isRouteInterface && isRouteAddress) return 0;
  // For mobile LAN access, prefer an active Wi-Fi address when one exists.
  // A phone on the same WLAN can then reach both the web UI and the relay.
  if (entry.wireless) return 1;
  if (isRouteInterface && isRouteAddress && entry.physical) return 2;
  if (isRouteInterface && entry.physical) return 3;
  if (entry.physical) return 4;
  if (isRouteInterface) return 5;
  return 6;
}

/**
 * Select real LAN addresses, preferring connected physical Wi-Fi for mobile
 * access, then a physical default-route NIC and other physical Ethernet NICs.
 * Virtual interfaces (Docker, VPN, bridges, etc.) are only a last resort.
 */
export function selectLanAddresses(entries, route = {}, override = "") {
  const usable = (Array.isArray(entries) ? entries : [])
    .filter(isUsableAddress)
    .map((entry) => ({ ...entry, name: String(entry.name ?? "").split("@")[0] }));

  const physical = usable.filter((entry) => !isVirtualInterface(entry.name));
  const pool = physical.length ? physical : usable;
  const unique = new Map();
  for (const entry of pool) {
    if (!unique.has(entry.address)) unique.set(entry.address, entry);
  }
  const sorted = [...unique.values()].sort((a, b) => rankInterface(a, route) - rankInterface(b, route));

  const requested = String(override ?? "").trim();
  if (requested) {
    const match = sorted.find((entry) => entry.address === requested);
    if (!match) {
      throw new Error(`NEXBRIDGE_LAN_IP_OVERRIDE=${requested} bukan alamat IPv4 aktif yang terdeteksi pada laptop.`);
    }
    return [match.address, ...sorted.filter((entry) => entry.address !== match.address).map((entry) => entry.address)];
  }

  return sorted.map((entry) => entry.address);
}
