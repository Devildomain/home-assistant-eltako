"""Migration of v1.x unique ids and device identifiers to the v2 scheme (issue #234).

The id translation is checked with real ids of one v1.5.10 installation and against the id
functions v2 itself uses (config_helpers.get_device_id), so a change of the v2 scheme makes
these tests fail instead of silently orphaning entities again.
"""
import asyncio
import inspect
from types import SimpleNamespace
from unittest import TestCase, mock

from eltakobus.util import AddressExpression

from custom_components.eltako import binary_sensor, button, datetime as eltako_datetime, sensor
from custom_components.eltako.config import config_helpers
from custom_components.eltako.config_flow import EltakoFlowHandler
from custom_components.eltako.const import CONF_BASE_ID, CONF_CORE_ENTRY, CONF_GATEWAY_DESCRIPTION, DOMAIN
from custom_components.eltako.core import migration_v1 as m

BASE_ID = AddressExpression.parse("FF-9A-18-00")
ZERO = AddressExpression.parse("00-00-00-00")


def v1_unique_id(gateway_id: int, address: str, key: str | None = None) -> str:
    """How v1.5.10 built unique ids (EltakoEntity._get_identifier in device.py)."""
    key = '' if key is None else '_' + key
    return f"eltako_gw{gateway_id}_{address}{key}".replace(' ', '_').replace('-', '_').lower()


class TestGatewayDescription(TestCase):

    def test_gateway_id_from_description(self):
        self.assertEqual(m.gateway_id_from_description("FGW14-USB (Id: 1, BaseId: FF-9A-18-00)"), 1)
        self.assertEqual(m.gateway_id_from_description("FGW14-USB (Id: 1)"), 1)
        self.assertIsNone(m.gateway_id_from_description("no id"))
        self.assertIsNone(m.gateway_id_from_description(None))

    def test_get_id_from_gateway_name_understands_v1_descriptions(self):
        """v2 starts even if the migration did not run and the description is still the v1 one."""
        self.assertEqual(config_helpers.get_id_from_gateway_name("GW1 - fgw14usb (Id: 1, BaseId: FF-AA-80-00)"), 1)
        self.assertEqual(config_helpers.get_id_from_gateway_name("GW - fam14 (Id: 12,BaseId: FF-AA-80-00)"), 12)
        self.assertEqual(config_helpers.get_id_from_gateway_name("GW1 - fgw14usb (Id: 87126)"), 87126)
        with self.assertRaises(ValueError):
            config_helpers.get_id_from_gateway_name("GW1 - fgw14usb")

    def test_description_is_rewritten(self):
        self.assertEqual(m.v2_gateway_description("FGW14-USB (Id: 1, BaseId: FF-9A-18-00)"), "FGW14-USB (Id: 1)")
        self.assertEqual(m.v2_gateway_description("FGW14-USB (Id: 1)"), "FGW14-USB (Id: 1)")


class TestEntityUniqueIds(TestCase):

    def test_device_entities(self):
        cases = {
            "eltako_gw1_00_00_00_1a": "eltako_gw_1_00_00_00_1a",            # cover Bad OG
            "eltako_gw1_00_00_15_2f": "eltako_gw_1_00_00_15_2f",            # FTS14EM push button
            "eltako_gw1_01_a6_fe_78": "eltako_01_a6_fe_78",                 # radio window handle
            "eltako_gw1_00_00_00_1a_teach_in_button": "eltako_gw_1_00_00_00_1a_teach_in_button",
            "eltako_gw1_ff_9a_18_00_gateway_connection_state": "eltako_ff_9a_18_00_gateway_connection_state",
        }
        for old, new in cases.items():
            self.assertEqual(m.v2_unique_id(old, 1, BASE_ID, "binary_sensor"), new, old)

    def test_device_entities_match_v2_id_function(self):
        for address in ["00-00-00-1A", "00-00-15-2F", "01-A6-FE-78", "FE-DB-12-34"]:
            for key in [None, "teach_in_button", "low_battery", "0"]:
                expected = config_helpers.get_device_id(1, AddressExpression.parse(address), key)
                self.assertEqual(m.v2_unique_id(v1_unique_id(1, address, key), 1, BASE_ID, "sensor"), expected,
                                 (address, key))

    def test_gateway_entities_match_v2_id_function(self):
        """Question of issue #234: do gateway entities follow eltako_<base_id>_<key> in v2?

        Only binary_sensor, button and datetime do. The gateway sensors use 00-00-00-00 in v2,
        which get_identifier leaves away: eltako_gw_<id>_<key>. And the reconnect button got a
        new key. v1 used the base id for all of them.
        """
        # platform, v1 key, v2 dev_id, v2 key
        cases = [
            ("binary_sensor", "Gateway_Connection_State", BASE_ID, "Gateway_Connection_State"),
            ("button", "gateway_1Serial Reconnection", BASE_ID, "gateway_1_serial_reconnection"),
            ("datetime", "Last Message Received", BASE_ID, "Last Message Received"),
            ("sensor", "Last Message Received", ZERO, "Last Message Received"),
            ("sensor", "Received Messages per Session", ZERO, "Received Messages per Session"),
            ("sensor", "Id", ZERO, "Id"),
            ("sensor", "Base Id", ZERO, "Base Id"),
            ("sensor", "Serial Path", ZERO, "Serial Path"),
            ("sensor", "USB Protocol", ZERO, "USB Protocol"),
            ("sensor", "Message Delay", ZERO, "Message Delay"),
            ("sensor", "Auto Connect Enabled", ZERO, "Auto Connect Enabled"),
        ]
        for platform, v1_key, v2_dev_id, v2_key in cases:
            old = v1_unique_id(1, "FF-9A-18-00", v1_key)
            expected = config_helpers.get_device_id(1, v2_dev_id, v2_key)
            self.assertEqual(m.v2_unique_id(old, 1, BASE_ID, platform), expected, (platform, v1_key))

    def test_v2_gateway_entities_use_the_addresses_assumed_above(self):
        """Guards the table above against changes of the v2 entity classes."""
        for cls in [sensor.GatewayLastReceivedMessage, sensor.GatewayReceivedMessagesInActiveSession,
                    sensor.GatewayBaseId, sensor.GatewayInfoField]:
            self.assertIn("dev_id=AddressExpression.parse('00-00-00-00')", inspect.getsource(cls.__init__), cls)
        for cls in [binary_sensor.GatewayConnectionState, button.GatewayReconnectButton,
                    eltako_datetime.GatewayLastReceivedMessage]:
            self.assertIn("gateway.base_id", inspect.getsource(cls.__init__), cls)
        self.assertIn('"_serial_reconnection"', inspect.getsource(button.GatewayReconnectButton.__init__))

    def test_base_id_zero(self):
        self.assertEqual(m.v2_unique_id("eltako_gw1_00_00_00_00_gateway_connection_state", 1, ZERO, "binary_sensor"),
                         config_helpers.get_device_id(1, ZERO, "Gateway_Connection_State"))

    def test_foreign_or_v2_ids_are_left_alone(self):
        self.assertIsNone(m.v2_unique_id("eltako_gw_1_00_00_00_1a", 1, BASE_ID))   # already v2
        self.assertIsNone(m.v2_unique_id("eltako_gw2_00_00_00_1a", 1, BASE_ID))    # other gateway
        self.assertIsNone(m.v2_unique_id("eltako_01_a6_fe_78", 1, BASE_ID))        # already v2
        self.assertIsNone(m.v2_unique_id("something_else", 1, BASE_ID))


class TestDeviceIdentifiers(TestCase):

    def test_device_identifiers(self):
        self.assertEqual(m.v2_device_identifier("00-00-00-1A", BASE_ID), "FF-9A-18-1A")
        self.assertIsNone(m.v2_device_identifier("01-A6-FE-78", BASE_ID))       # radio: unchanged
        self.assertIsNone(m.v2_device_identifier("/dev/ttyUSB0", BASE_ID))      # gateway
        self.assertIsNone(m.v2_device_identifier("FF-9A-18-1A", BASE_ID))       # already v2


# ---------------------------------------------------------------------------------------------
# registry rewrite with small fakes of the Home Assistant registries

class FakeEntityRegistry:
    def __init__(self, entities):
        self.entities = {e.entity_id: e for e in entities}

    def entries_for(self, entry_id):
        return [e for e in self.entities.values() if e.config_entry_id == entry_id]

    def async_get_entity_id(self, domain, platform, unique_id):
        for e in self.entities.values():
            if e.domain == domain and e.platform == platform and e.unique_id == unique_id:
                return e.entity_id
        return None

    def async_update_entity(self, entity_id, new_unique_id):
        assert self.async_get_entity_id(self.entities[entity_id].domain, DOMAIN, new_unique_id) is None
        self.entities[entity_id].unique_id = new_unique_id


class FakeDeviceRegistry:
    def __init__(self, devices):
        self.devices = {d.id: d for d in devices}

    def entries_for(self, entry_id):
        return [d for d in self.devices.values() if d.config_entry_id == entry_id]

    def async_get_device(self, identifiers):
        for d in self.devices.values():
            if d.identifiers & identifiers:
                return d
        return None

    def async_update_device(self, device_id, new_identifiers):
        self.devices[device_id].identifiers = new_identifiers


def entity(entity_id, unique_id, entry_id="e1"):
    return SimpleNamespace(entity_id=entity_id, unique_id=unique_id, domain=entity_id.split('.')[0],
                           platform=DOMAIN, config_entry_id=entry_id)


def device(device_id, identifier, entry_id="e1"):
    return SimpleNamespace(id=device_id, name=device_id, identifiers={(DOMAIN, identifier)}, config_entry_id=entry_id)


class FakeConfigEntries:
    def async_update_entry(self, entry, data=None, minor_version=None):
        if data is not None:
            entry.data = data
        if minor_version is not None:
            entry.minor_version = minor_version


def config_entry(description="FGW14-USB (Id: 1, BaseId: FF-9A-18-00)", minor_version=1, **data):
    if description is not None:
        data[CONF_GATEWAY_DESCRIPTION] = description
    return SimpleNamespace(entry_id="e1", version=1, minor_version=minor_version, data=data)


def yaml_config(*gateways):
    async def get_integration_config(hass, domain):
        return {DOMAIN: {"gateway": list(gateways)}}
    return get_integration_config


class TestRegistryMigration(TestCase):

    def setUp(self):
        self.ent_reg = FakeEntityRegistry([
            entity("cover.bad_og", "eltako_gw1_00_00_00_1a"),
            entity("sensor.window", "eltako_gw1_01_a6_fe_78"),
            entity("sensor.gw_base_id", "eltako_gw1_ff_9a_18_00_base_id"),
            entity("binary_sensor.gw_connected", "eltako_gw1_ff_9a_18_00_gateway_connection_state"),
            # same radio device on a second v1 gateway: already migrated there -> must be skipped
            entity("binary_sensor.window_gw2", "eltako_01_a6_fe_78", entry_id="e2"),
            entity("binary_sensor.window", "eltako_gw1_01_a6_fe_78"),
        ])
        self.dev_reg = FakeDeviceRegistry([
            device("bus", "00-00-00-1A"),
            device("radio", "01-A6-FE-78"),
            device("gateway", "/dev/ttyUSB0"),
            device("bus_dup", "00-00-00-2B"),
            device("v2_dup", "FF-9A-18-2B", entry_id="e2"),
        ])
        self.hass = SimpleNamespace(config_entries=FakeConfigEntries(), data={})
        patches = [
            mock.patch.object(m.er, "async_get", return_value=self.ent_reg),
            mock.patch.object(m.dr, "async_get", return_value=self.dev_reg),
            mock.patch.object(m.er, "async_entries_for_config_entry", side_effect=lambda r, i: r.entries_for(i)),
            mock.patch.object(m.dr, "async_entries_for_config_entry", side_effect=lambda r, i: r.entries_for(i)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def migrate(self, entry, *gateways):
        gateways = gateways or ({"id": 1, CONF_BASE_ID: "FF-9A-18-00", "device_type": "fgw14usb"},)
        return asyncio.run(m.async_migrate_entry(self.hass, entry, get_integration_config=yaml_config(*gateways)))

    def uid(self, entity_id):
        return self.ent_reg.entities[entity_id].unique_id

    def identifiers(self, device_id):
        return self.dev_reg.devices[device_id].identifiers

    def test_v1_entry_is_migrated(self):
        entry = config_entry()
        with self.assertLogs(m.LOGGER, level="INFO") as logs:
            self.assertTrue(self.migrate(entry))

        self.assertEqual(self.uid("cover.bad_og"), "eltako_gw_1_00_00_00_1a")
        self.assertEqual(self.uid("sensor.window"), "eltako_01_a6_fe_78")       # other domain, no clash
        self.assertEqual(self.uid("sensor.gw_base_id"), "eltako_gw_1_base_id")
        self.assertEqual(self.uid("binary_sensor.gw_connected"), "eltako_ff_9a_18_00_gateway_connection_state")
        self.assertEqual(self.uid("binary_sensor.window"), "eltako_gw1_01_a6_fe_78")   # skipped, taken by e2
        self.assertEqual(self.uid("binary_sensor.window_gw2"), "eltako_01_a6_fe_78")

        self.assertEqual(self.identifiers("bus"), {(DOMAIN, "FF-9A-18-1A")})
        self.assertEqual(self.identifiers("radio"), {(DOMAIN, "01-A6-FE-78")})
        self.assertEqual(self.identifiers("gateway"), {(DOMAIN, "/dev/ttyUSB0")})
        self.assertEqual(self.identifiers("bus_dup"), {(DOMAIN, "00-00-00-2B")})     # skipped, exists

        self.assertEqual(entry.data[CONF_GATEWAY_DESCRIPTION], "FGW14-USB (Id: 1)")
        self.assertEqual(entry.minor_version, EltakoFlowHandler.MINOR_VERSION)
        summary = [line for line in logs.output if line.startswith("INFO")][-1]
        self.assertIn("4 entities migrated, 1 entities skipped, 1 devices migrated, 1 devices skipped", summary)

    def test_migration_is_idempotent(self):
        self.migrate(config_entry())
        before = {e: self.uid(e) for e in self.ent_reg.entities}
        entry = config_entry("FGW14-USB (Id: 1)")
        self.assertTrue(self.migrate(entry))
        self.assertEqual(before, {e: self.uid(e) for e in self.ent_reg.entities})
        self.assertEqual(self.identifiers("bus"), {(DOMAIN, "FF-9A-18-1A")})

    def test_core_entry_only_gets_the_new_version(self):
        entry = config_entry(description=None, **{CONF_CORE_ENTRY: True})
        self.assertTrue(self.migrate(entry))
        self.assertEqual(entry.minor_version, 2)
        self.assertEqual(self.uid("cover.bad_og"), "eltako_gw1_00_00_00_1a")

    def test_current_entry_is_not_touched(self):
        entry = config_entry(minor_version=2)
        self.assertTrue(self.migrate(entry))
        self.assertEqual(self.uid("cover.bad_og"), "eltako_gw1_00_00_00_1a")

    def test_missing_gateway_configuration_aborts_and_is_retried(self):
        entry = config_entry()
        with self.assertLogs(m.LOGGER, level="ERROR"):
            self.assertFalse(self.migrate(entry, {"id": 2, CONF_BASE_ID: "FF-00-00-00", "device_type": "fgw14usb"}))
        self.assertEqual(entry.minor_version, 1)
        self.assertEqual(self.uid("cover.bad_og"), "eltako_gw1_00_00_00_1a")

    def test_description_without_id_aborts(self):
        with self.assertLogs(m.LOGGER, level="ERROR"):
            self.assertFalse(self.migrate(config_entry("FGW14-USB")))

    def test_newer_version_is_refused(self):
        entry = config_entry()
        entry.version = 2
        with self.assertLogs(m.LOGGER, level="ERROR"):
            self.assertFalse(self.migrate(entry))

    def test_hook_is_exported_for_home_assistant(self):
        import custom_components.eltako as integration
        self.assertIs(integration.async_migrate_entry, m.async_migrate_entry)
