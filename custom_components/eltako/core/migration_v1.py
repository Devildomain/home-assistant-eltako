"""One-time migration of v1.x installations to the v2 identity scheme.

v1.5.x and v2.2.x build different unique ids and device identifiers for the
same physical device. Without a migration, v2 creates every entity and device
a second time and the v1 ones are left unavailable (issue #234).

| What                       | v1.5.10                                   | v2.2.1                                    |
|----------------------------|-------------------------------------------|-------------------------------------------|
| entity, bus address        | eltako_gw1_00_00_00_1a                    | eltako_gw_1_00_00_00_1a                   |
| entity, radio address      | eltako_gw1_01_a6_fe_78                    | eltako_01_a6_fe_78                        |
| gateway binary_sensor,     | eltako_gw1_ff_9a_18_00_<key>              | eltako_ff_9a_18_00_<key>                  |
|   button, datetime         |                                           |                                           |
| gateway sensors (info      | eltako_gw1_ff_9a_18_00_<key>              | eltako_gw_1_<key>                         |
|   fields, counters)        |   (address = base id)                     |   (address 00-00-00-00, left away)        |
| reconnect button key       | gateway_1Serial Reconnection              | gateway_1_serial_reconnection             |
| device, bus address        | ("eltako", "00-00-00-1A")                 | ("eltako", "FF-9A-18-1A")                 |
| device, radio address      | ("eltako", "01-A6-FE-78")                 | unchanged                                 |
| gateway description        | "... (Id: 1, BaseId: ...)"                | "... (Id: 1)"                             |

The migration only rewrites unique ids and identifiers in the registries.
Entity ids, names, areas, labels and therefore every automation, group
helper and dashboard keep pointing to the same entities.

It runs from async_migrate_entry() for config entries older than
config_flow.EltakoFlowHandler.MINOR_VERSION 2 and is idempotent: ids which are
already in the v2 scheme do not match the v1 pattern and are left alone.
"""
from __future__ import annotations

import re

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.reload import async_integration_yaml_config

from eltakobus.util import AddressExpression, b2s

from ..config import config_helpers
from ..config.schema import CONFIG_SCHEMA
from ..const import CONF_BASE_ID, CONF_CORE_ENTRY, CONF_GATEWAY_DESCRIPTION, DOMAIN, LOGGER

MIGRATED_MINOR_VERSION = 2

# "eltako_gw1_00_00_00_1a" or "eltako_gw1_00_00_00_1a_<description key>"
_V1_UNIQUE_ID = re.compile(r"^eltako_gw(?P<gw>\d+)_(?P<addr>(?:[0-9a-f]{2}_){3}[0-9a-f]{2})(?P<rest>_.*)?$")
_V1_DEVICE_ADDRESS = re.compile(r"^(?:[0-9A-F]{2}-){3}[0-9A-F]{2}$")
# v1 key "gateway_1Serial Reconnection" became "gateway_1_serial_reconnection" in v2
_V1_RECONNECT_KEY = re.compile(r"^_gateway_(?P<n>\d+)serial_reconnection$")
_ZERO_ADDRESS = "00_00_00_00"

# Gateway entities of these platforms are built with dev_id 00-00-00-00 in v2 (GatewayInfoField,
# GatewayBaseId, GatewayLastReceivedMessage, GatewayReceivedMessagesInActiveSession in sensor.py),
# whereas v1 used the base id. All other gateway entities keep the base id.
_PLATFORMS_WITH_ZERO_GATEWAY_ADDRESS = {"sensor"}


def gateway_id_from_description(description: str) -> int | None:
    """Read the gateway id from v1 ("(Id: 1, BaseId: ...)") and v2 ("(Id: 1)") descriptions."""
    try:
        return config_helpers.get_id_from_gateway_name(description)
    except ValueError:
        return None


def _underscore_address(address: AddressExpression) -> str:
    return b2s(address[0], '_').lower()


def v2_unique_id(v1_unique_id: str, gateway_id: int, base_id: AddressExpression | None = None,
                 platform: str | None = None) -> str | None:
    """Translate a v1 unique id into the v2 scheme, or None if it is not a v1 id of this gateway.

    base_id and platform (entity domain such as "sensor") are needed to recognize the gateway's own
    sensors, which v2 identifies without an address.
    """
    match = _V1_UNIQUE_ID.match(v1_unique_id)
    if match is None or int(match.group("gw")) != gateway_id:
        return None

    addr = match.group("addr")
    rest = match.group("rest") or ""
    rest = _V1_RECONNECT_KEY.sub(r"_gateway_\g<n>_serial_reconnection", rest)

    # v2 leaves the address 00-00-00-00 away (it means "the gateway itself")
    gateway_sensor = (base_id is not None and platform in _PLATFORMS_WITH_ZERO_GATEWAY_ADDRESS
                      and addr == _underscore_address(base_id))
    if addr == _ZERO_ADDRESS or gateway_sensor:
        return f"eltako_gw_{gateway_id}{rest or '_'}"

    # v2 keeps the gateway part only for local (bus) addresses 00-00-xx-xx
    if addr.startswith("00_00_"):
        return f"eltako_gw_{gateway_id}_{addr}{rest}"
    return f"eltako_{addr}{rest}"


def v2_device_identifier(v1_identifier: str, base_id: AddressExpression) -> str | None:
    """Local bus addresses are identified by their external address (base id + local) in v2."""
    if not _V1_DEVICE_ADDRESS.match(v1_identifier):
        return None  # e.g. the gateway itself, identified by its serial path
    address = AddressExpression.parse(v1_identifier)
    if not address.is_local_address():
        return None  # radio devices keep their identifier
    return b2s(address.add(base_id)[0])


def v2_gateway_description(description: str) -> str:
    """"FGW14-USB (Id: 1, BaseId: FF-9A-18-00)" -> "FGW14-USB (Id: 1)"."""
    return re.sub(r"\(Id:\s*(\d+)[^)]*\)", r"(Id: \1)", description)


async def async_migrate_v1_entry(hass: HomeAssistant, entry: ConfigEntry, gateway_id: int,
                                 base_id: AddressExpression) -> bool:
    """Rewrite the registry entries of one v1 gateway config entry."""
    ent_reg = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    # 1. entities: unique id only, entity_id stays as it is
    entities_migrated = entities_skipped = 0
    for entity in list(er.async_entries_for_config_entry(ent_reg, entry.entry_id)):
        new_uid = v2_unique_id(entity.unique_id, gateway_id, base_id, entity.domain)
        if new_uid is None or new_uid == entity.unique_id:
            continue
        # unique ids are unique per (domain, platform) across all config entries
        taken_by = ent_reg.async_get_entity_id(entity.domain, entity.platform, new_uid)
        if taken_by is not None:
            # e.g. left over from a v2 start without migration: never overwrite, report it
            LOGGER.warning("Migration v1->v2: unique id %s already belongs to %s, %s (%s) skipped",
                           new_uid, taken_by, entity.entity_id, entity.unique_id)
            entities_skipped += 1
            continue
        ent_reg.async_update_entity(entity.entity_id, new_unique_id=new_uid)
        entities_migrated += 1

    # 2. devices: identifiers of local bus devices
    devices_migrated = devices_skipped = 0
    for device in list(dr.async_entries_for_config_entry(dev_reg, entry.entry_id)):
        new_identifiers = set()
        changed = False
        for domain, value in device.identifiers:
            new_value = v2_device_identifier(value, base_id) if domain == DOMAIN else None
            if new_value is None:
                new_identifiers.add((domain, value))
            elif dev_reg.async_get_device(identifiers={(DOMAIN, new_value)}) is None:
                new_identifiers.add((DOMAIN, new_value))
                changed = True
            else:
                LOGGER.warning("Migration v1->v2: device identifier %s already exists, device %s (%s) skipped",
                               new_value, device.name, value)
                devices_skipped += 1
                new_identifiers.add((domain, value))
        if changed:
            dev_reg.async_update_device(device.id, new_identifiers=new_identifiers)
            devices_migrated += 1

    # 3. gateway description in the v2 format
    data = dict(entry.data)
    data[CONF_GATEWAY_DESCRIPTION] = v2_gateway_description(data[CONF_GATEWAY_DESCRIPTION])
    hass.config_entries.async_update_entry(entry, data=data, minor_version=MIGRATED_MINOR_VERSION)

    LOGGER.info("Migration v1->v2 of gateway %d (config entry %s) finished: "
                "%d entities migrated, %d entities skipped, %d devices migrated, %d devices skipped",
                gateway_id, entry.entry_id, entities_migrated, entities_skipped, devices_migrated, devices_skipped)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry,
                              get_integration_config=async_integration_yaml_config) -> bool:
    """Home Assistant hook: migrate a config entry to the current version. False aborts its setup."""
    if entry.version > 1:
        LOGGER.error("Config entry %s has version %s.%s which is newer than this integration; downgrade not supported.",
                     entry.entry_id, entry.version, entry.minor_version)
        return False
    if entry.minor_version >= MIGRATED_MINOR_VERSION:
        return True

    description = entry.data.get(CONF_GATEWAY_DESCRIPTION)
    if entry.data.get(CONF_CORE_ENTRY) or not description:
        # the entry of the integration itself carries no gateway and no v1 ids
        hass.config_entries.async_update_entry(entry, minor_version=MIGRATED_MINOR_VERSION)
        return True

    gateway_id = gateway_id_from_description(description)
    if gateway_id is None:
        LOGGER.error("Migration v1->v2: no gateway id in description '%s' of config entry %s",
                     description, entry.entry_id)
        return False

    # base id from the gateway configuration (configuration.yaml, plus gateways created in the ui)
    gateway_conf = await config_helpers.async_find_gateway_config_by_id(
        gateway_id, hass, CONFIG_SCHEMA, get_integration_config)
    if not gateway_conf or not gateway_conf.get(CONF_BASE_ID):
        LOGGER.error("Migration v1->v2: no gateway with id %d and base_id found in the configuration. "
                     "The migration is retried on the next start.", gateway_id)
        return False

    base_id = AddressExpression.parse(str(gateway_conf[CONF_BASE_ID]))
    return await async_migrate_v1_entry(hass, entry, gateway_id, base_id)
