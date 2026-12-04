"""Regression tests for upgrades from the v1.x gateway config-entry format."""

from unittest import IsolatedAsyncioTestCase, mock

from custom_components.eltako.core import integration
from custom_components.eltako.const import CONF_GATEWAY_DESCRIPTION


class LegacyEntry:
    def __init__(self, description: str):
        self.data = {CONF_GATEWAY_DESCRIPTION: description, 'serial_path': '/dev/ttyUSB0'}
        self.title = description
        self.unique_id = description


class ConfigEntries:
    def __init__(self):
        self.updated = None

    def async_update_entry(self, *, entry, data=None, title=None, unique_id=None):
        self.updated = (entry, data, title, unique_id)
        entry.data = dict(data or entry.data)
        if title is not None:
            entry.title = title
        if unique_id is not None:
            entry.unique_id = unique_id


class Hass:
    def __init__(self):
        self.config_entries = ConfigEntries()


class EntityRegistry:
    def __init__(self, entities=None):
        self.entities = {entity.entity_id: entity for entity in (entities or [])}

    def async_update_entity(self, entity_id, *, new_unique_id):
        self.entities[entity_id].unique_id = new_unique_id


class DeviceRegistry:
    def __init__(self, devices=None):
        self.devices = {device.id: device for device in (devices or [])}

    def async_update_device(self, device_id, *, new_identifiers):
        self.devices[device_id].identifiers = new_identifiers


class RegistryEntity:
    platform = 'eltako'

    def __init__(self, unique_id, entity_id='switch.smart_plug'):
        self.entity_id = entity_id
        self.unique_id = unique_id


class RegistryDevice:
    def __init__(self):
        self.id = 'device-1'
        self.identifiers = {('eltako', '00-00-00-01')}


class TestConfigEntryMigration(IsolatedAsyncioTestCase):
    async def test_v1_gateway_description_is_migrated_without_losing_connection_data(self):
        entry = LegacyEntry('FAM14 - fam14 (Id: 1, BaseId: FF-AA-80-00)')
        hass = Hass()
        entities = EntityRegistry([
            RegistryEntity('eltako_gw1_00_00_00_01_temperature'),
            RegistryEntity('eltako_gw1_05_1c_0d_4f', 'sensor.smart_plug_power'),
        ])
        devices = DeviceRegistry([RegistryDevice()])

        with mock.patch.object(integration.er, 'async_get', return_value=entities), \
             mock.patch.object(integration.dr, 'async_get', return_value=devices):
            self.assertTrue(await integration.async_migrate_entry(hass, entry))

        self.assertEqual(entry.data[CONF_GATEWAY_DESCRIPTION], 'FAM14 - fam14 (Id: 1)')
        self.assertEqual(entry.data['serial_path'], '/dev/ttyUSB0')
        self.assertEqual(entry.title, 'FAM14 - fam14 (Id: 1)')
        self.assertEqual(entry.unique_id, 'FAM14 - fam14 (Id: 1)')
        # Entities keep their configured local address (core/entity.py uses
        # get_device_id(gateway.dev_id, self.dev_id, ...)); only the device identifier
        # below moves to the external address.
        self.assertEqual(entities.entities['switch.smart_plug'].unique_id,
                         'eltako_gw_1_00_00_00_01_temperature')
        # A wireless v1 entity had the gateway id even though v2 treats radio as
        # one shared bus. Its entity_id remains unchanged while only unique_id moves.
        wireless = entities.entities['sensor.smart_plug_power']
        self.assertEqual(wireless.unique_id, 'eltako_05_1c_0d_4f')
        self.assertEqual(devices.devices['device-1'].identifiers,
                         {('eltako', 'FF-AA-80-01')})

    async def test_current_gateway_description_is_left_unchanged(self):
        entry = LegacyEntry('FAM14 - fam14 (Id: 1)')
        hass = Hass()

        with mock.patch.object(integration.er, 'async_get', return_value=EntityRegistry()), \
             mock.patch.object(integration.dr, 'async_get', return_value=DeviceRegistry()):
            self.assertTrue(await integration.async_migrate_entry(hass, entry))

        self.assertEqual(entry.data[CONF_GATEWAY_DESCRIPTION], 'FAM14 - fam14 (Id: 1)')
        self.assertIsNone(hass.config_entries.updated)


class TestV1UniqueIdsMatchRuntimeIds(IsolatedAsyncioTestCase):
    """The migrated unique_id must equal the one the v2 entity generates at runtime.

    Otherwise Home Assistant does not find the migrated registry entry and creates a
    duplicate entity after the restart (issue #234).
    """

    def test_migrated_ids_equal_get_device_id(self):
        from eltakobus.util import AddressExpression
        from custom_components.eltako.config import config_helpers

        gw = 1
        old_prefix = f"eltako_gw{gw}_"
        base_id = AddressExpression.parse('FF-9A-18-00')
        # (v1 unique_id, address the v2 entity is configured with, v2 description key)
        cases = [
            ('eltako_gw1_00_00_00_1a', '00-00-00-1A', None),                       # FSB14 cover (bus)
            ('eltako_gw1_00_00_15_2f', '00-00-15-2F', None),                       # FTS14EM input (bus)
            ('eltako_gw1_00_00_00_01_temperature', '00-00-00-01', 'temperature'),
            ('eltako_gw1_00_00_00_1a_teach_in_button', '00-00-00-1A', 'teach_in_button'),
            ('eltako_gw1_01_a6_fe_78', '01-A6-FE-78', None),                       # radio window handle
            ('eltako_gw1_ff_9a_18_00_gateway_connection_state', 'FF-9A-18-00', 'Gateway_Connection_State'),
            ('eltako_gw1_ff_9a_18_00_gateway_1serial_reconnection', 'FF-9A-18-00', 'gateway_1_serial_reconnection'),
        ]
        for v1_id, address, key in cases:
            expected = config_helpers.get_device_id(gw, AddressExpression.parse(address), key)
            for base in (base_id, None):
                with self.subTest(v1_id=v1_id, base_id=base):
                    self.assertEqual(
                        integration._v2_unique_id_from_v1(v1_id, old_prefix, gw, base), expected)
