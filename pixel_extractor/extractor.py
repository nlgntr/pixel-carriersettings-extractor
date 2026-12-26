import glob
import gzip
import os
import shutil
import sqlite3
import struct
import subprocess
import zipfile

from .common import (
    MODEM_EXYNOS_5300,
    MODEM_EXYNOS_5400,
    MODEM_MEDIATEK_M90,
    extract_partition_img,
    get_modem_family,
    parse_image_name,
)
from .mcf import build_mdota_manifest, serialize_mdota_manifest_toml, write_mdota_markdown_sheets
from .ota import OtaArchive, PartitionFS, is_ota_source, open_partition_fs, open_source_archive


def extract_partition_to_directory(
    fz: str,
    codename: str,
    partition_name: str,
    temp_img_path: str,
    extract_dir: str,
) -> bool:
    """Extracts partition image (ext4 or EROFS) from factory ZIP into extract_dir."""
    if not extract_partition_img(fz, codename, partition_name, temp_img_path):
        return False
    os.makedirs(extract_dir, exist_ok=True)
    try:
        res = subprocess.run(['fsck.erofs', f'--extract={extract_dir}', temp_img_path], capture_output=True, text=True)
        if res.returncode == 0:
            return True
    except Exception:
        pass
    try:
        from ext4 import Volume
        with open(temp_img_path, 'rb') as f:
            vol = Volume(f)

            def _extract_inode(inode, out_path):
                for entry, ftype in inode.opendir():
                    name = (
                        getattr(entry, 'name_str', None)
                        or getattr(entry, 'name', b'').decode('utf-8', errors='ignore')
                    )
                    if name in ('.', '..'):
                        continue
                    child_path = os.path.join(out_path, name)
                    if ftype == 2:
                        os.makedirs(child_path, exist_ok=True)
                        _extract_inode(vol.inodes[entry.inode], child_path)
                    else:
                        data = vol.inodes[entry.inode].open().read()
                        with open(child_path, 'wb') as out_f:
                            out_f.write(data)

            _extract_inode(vol.inode_at('/'), extract_dir)
            return True
    except Exception as e:
        print(f'Error opening partition volume: {e}')
        return False

# ==============================================================================
# SECTION 1: PROTOBUF PARSERS & HELPERS
# ==============================================================================

def parse_protobuf_carrier(data):
    """Parse a flat Protobuf message for CarrierSettings configs."""
    pos = 0
    fields = []
    while pos < len(data):
        key = 0
        shift = 0
        while True:
            if pos >= len(data):
                break
            b = data[pos]
            pos += 1
            key |= (b & 0x7f) << shift
            if not (b & 0x80):
                break
            shift += 7
        if pos >= len(data) and key == 0:
            break

        field_num = key >> 3
        wire_type = key & 7

        if wire_type == 0:
            val = 0
            shift = 0
            while True:
                if pos >= len(data):
                    break
                b = data[pos]
                pos += 1
                val |= (b & 0x7f) << shift
                if not (b & 0x80):
                    break
                shift += 7
            fields.append((field_num, 'varint', val))
        elif wire_type == 2:
            length = 0
            shift = 0
            while True:
                if pos >= len(data):
                    break
                b = data[pos]
                pos += 1
                length |= (b & 0x7f) << shift
                if not (b & 0x80):
                    break
                shift += 7
            if pos + length <= len(data):
                val = data[pos:pos+length]
                pos += length
                fields.append((field_num, 'length_delimited', val))
            else:
                break
        elif wire_type == 5:
            if pos + 4 <= len(data):
                val = struct.unpack('<I', data[pos:pos+4])[0]
                pos += 4
                fields.append((field_num, '32bit', val))
            else:
                break
        elif wire_type == 1:
            if pos + 8 <= len(data):
                val = struct.unpack('<Q', data[pos:pos+8])[0]
                pos += 8
                fields.append((field_num, '64bit', val))
            else:
                break
        else:
            break
    return fields

def parse_varint(data, pos):
    """Parse a single varint from bytes."""
    val = 0
    shift = 0
    while pos < len(data):
        b = data[pos]
        val |= (b & 0x7f) << shift
        pos += 1
        if not (b & 0x80):
            break
        shift += 7
    return val, pos

def parse_protobuf_uecap(data, start=0, end=None):
    """Parse Protobuf fields recursively for UE capability configs."""
    if end is None:
        end = len(data)
    pos = start
    fields = []
    while pos < end:
        if pos >= len(data):
            break
        try:
            tag_byte, pos = parse_varint(data, pos)
        except IndexError:
            break
        wire_type = tag_byte & 0x07
        field_num = tag_byte >> 3

        if wire_type == 0:  # Varint
            try:
                val, pos = parse_varint(data, pos)
                fields.append((field_num, 'varint', val))
            except IndexError:
                break
        elif wire_type == 2:  # Length-delimited
            try:
                length, pos = parse_varint(data, pos)
                val = data[pos:pos+length]
                pos += length
                fields.append((field_num, 'length_delimited', val))
            except IndexError:
                break
        elif wire_type == 5:  # 32-bit
            if pos + 4 <= len(data):
                val = struct.unpack('<I', data[pos:pos+4])[0]
                pos += 4
                fields.append((field_num, '32bit', val))
            else:
                break
        elif wire_type == 1:  # 64-bit
            if pos + 8 <= len(data):
                val = struct.unpack('<Q', data[pos:pos+8])[0]
                pos += 8
                fields.append((field_num, '64bit', val))
            else:
                break
        else:
            break
    return fields


# ==============================================================================
# SECTION 2: CARRIER SETTINGS EXTRACTOR
# ==============================================================================

def parse_timestamp(data):
    """Parse a timestamp value from a Protobuf message."""
    fields = parse_protobuf_carrier(data)
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'varint':
            return val
    return None

def parse_apn_item(data):
    """Parse one APN definition from a Protobuf message."""
    fields = parse_protobuf_carrier(data)
    apn = {}
    types = []
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            apn['name'] = val.decode('utf-8', errors='ignore')
        elif fnum == 2 and ftype == 'length_delimited':
            apn['value'] = val.decode('utf-8', errors='ignore')
        elif fnum == 3 and ftype == 'varint':
            enum_map = {
                0: "all", 1: "default", 2: "mms", 3: "supl", 4: "dun",
                5: "hipri", 6: "fota", 7: "ims", 8: "cbs", 9: "ia",
                10: "emergency", 11: "xcap", 12: "ut", 13: "rcs"
            }
            types.append(enum_map.get(val, str(val)))
        elif fnum == 4 and ftype == 'length_delimited':
            apn['bearer_bitmask'] = val.decode('utf-8', errors='ignore')
        elif fnum == 5 and ftype == 'length_delimited':
            apn['server'] = val.decode('utf-8', errors='ignore')
        elif fnum == 6 and ftype == 'length_delimited':
            apn['proxy'] = val.decode('utf-8', errors='ignore')
        elif fnum == 7 and ftype == 'length_delimited':
            apn['port'] = val.decode('utf-8', errors='ignore')
        elif fnum == 8 and ftype == 'length_delimited':
            apn['user'] = val.decode('utf-8', errors='ignore')
        elif fnum == 9 and ftype == 'length_delimited':
            apn['password'] = val.decode('utf-8', errors='ignore')
        elif fnum == 10 and ftype == 'varint':
            apn['authtype'] = val
        elif fnum == 11 and ftype == 'length_delimited':
            apn['mmsc'] = val.decode('utf-8', errors='ignore')
        elif fnum == 12 and ftype == 'length_delimited':
            apn['mmsc_proxy'] = val.decode('utf-8', errors='ignore')
        elif fnum == 13 and ftype == 'length_delimited':
            apn['mmsc_proxy_port'] = val.decode('utf-8', errors='ignore')
        elif fnum == 14 and ftype == 'varint':
            enum_map = {0: "ip", 1: "ipv6", 2: "ipv4v6", 3: "ppp", 4: "non_ip"}
            apn['protocol'] = enum_map.get(val, str(val))
        elif fnum == 15 and ftype == 'varint':
            enum_map = {0: "ip", 1: "ipv6", 2: "ipv4v6", 3: "ppp", 4: "non_ip"}
            apn['roaming_protocol'] = enum_map.get(val, str(val))
        elif fnum == 16 and ftype == 'varint':
            apn['mtu'] = val
        elif fnum == 17 and ftype == 'varint':
            apn['profile_id'] = val
        elif fnum == 18 and ftype == 'varint':
            apn['max_conns'] = val
        elif fnum == 19 and ftype == 'varint':
            apn['wait_time'] = val
        elif fnum == 20 and ftype == 'varint':
            apn['max_conns_time'] = val
        elif fnum == 22 and ftype == 'varint':
            apn['modem_cognitive'] = bool(val)
        elif fnum == 23 and ftype == 'varint':
            apn['user_visible'] = bool(val)
        elif fnum == 24 and ftype == 'varint':
            apn['user_editable'] = bool(val)
    if types:
        apn['type'] = types
    return apn

def parse_carrier_apns(data):
    """Parse APN definitions from a carrier settings message."""
    fields = parse_protobuf_carrier(data)
    apns = []
    for fnum, ftype, val in fields:
        if fnum in (1, 2) and ftype == 'length_delimited':
            apns.append(parse_apn_item(val))
    return apns

def parse_text_array(data):
    """Parse a repeated text field into a list."""
    fields = parse_protobuf_carrier(data)
    arr = []
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            arr.append(val.decode('utf-8', errors='ignore'))
    return arr

def _signed_varint(val: int) -> int:
    """Converts a 64-bit unsigned two's-complement protobuf varint to a signed int."""
    if val >= (1 << 63):
        return val - (1 << 64)
    return val


def parse_int_array(data):
    """Parse a repeated or packed signed integer field into a list."""
    fields = parse_protobuf_carrier(data)
    arr = []
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'varint':
            arr.append(_signed_varint(val))
        elif fnum == 1 and ftype == 'length_delimited':
            # Packed repeated varints inside field 1.
            pos = 0
            while pos < len(val):
                item, new_pos = parse_varint(val, pos)
                if new_pos <= pos:
                    break
                arr.append(_signed_varint(item))
                pos = new_pos
    return arr

def clean_config_key(key):
    """Remove a carrier config value type suffix from a key."""
    for suffix in (
        '_bool',
        '_string',
        '_int_array',
        '_int',
        '_string_array',
        '_bundle',
        '_long',
        '_double',
    ):
        if key.endswith(suffix):
            return key[:-len(suffix)]
    return key

def parse_config_value(fnum, ftype, val):
    """Parse a typed carrier config value."""
    if fnum == 2 and ftype == 'length_delimited':
        return val.decode('utf-8', errors='ignore')
    elif fnum in (3, 4) and ftype == 'varint':
        if val & 0x8000000000000000:
            return val - 0x10000000000000000
        return val
    elif fnum == 5 and ftype == 'varint':
        return bool(val)
    elif fnum == 6 and ftype == 'length_delimited':
        return parse_text_array(val)
    elif fnum == 7 and ftype == 'length_delimited':
        return parse_int_array(val)
    elif fnum == 8 and ftype == 'length_delimited':
        return build_config_dict(parse_carrier_config(val))
    elif fnum == 9 and ftype == '64bit':
        return struct.unpack('<d', struct.pack('<Q', val))[0]
    return None

def parse_config_item(data):
    """Parse one key-value item from a carrier config message."""
    fields = parse_protobuf_carrier(data)
    key = ""
    value = None
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            key = val.decode('utf-8', errors='ignore')
        elif fnum in (2, 3, 4, 5, 6, 7, 8, 9):
            value = parse_config_value(fnum, ftype, val)
    return key, value

def parse_carrier_config(data):
    """Parse all key-value items from a carrier config message."""
    fields = parse_protobuf_carrier(data)
    configs = []
    for fnum, ftype, val in fields:
        if fnum in (1, 2) and ftype == 'length_delimited':
            configs.append(parse_config_item(val))
    return configs

def build_config_dict(configs):
    """Build a nested dictionary from dotted carrier config keys."""
    d = {}
    for k, v in configs:
        if not k:
            continue
        cleaned_k = clean_config_key(k)

        parts = cleaned_k.split('.')
        curr = d
        for part in parts[:-1]:
            if part not in curr or not isinstance(curr[part], dict):
                curr[part] = {}
            curr = curr[part]

        if isinstance(v, dict):
            cleaned_v = {}
            for vk, vv in v.items():
                cleaned_v[clean_config_key(vk)] = vv
            v = cleaned_v

        curr[parts[-1]] = v
    return d

def format_toml_value(val):
    """Format a Python value as TOML."""
    if isinstance(val, bool):
        return "true" if val else "false"
    elif isinstance(val, int):
        return str(val)
    elif isinstance(val, float):
        return str(val)
    elif isinstance(val, str):
        escaped = val.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')
        return f'"{escaped}"'
    elif isinstance(val, list):
        if not val:
            return "[]"
        elem_strs = [format_toml_value(x) for x in val]
        if len(elem_strs) <= 3:
            return f"[ {', '.join(elem_strs)} ]"
        else:
            return "[\n    " + ",\n    ".join(elem_strs) + "\n]"
    elif isinstance(val, dict):
        pairs = []
        for k, v in sorted(val.items()):
            if v is not None:
                pairs.append(f"{k} = {format_toml_value(v)}")
        return "{ " + ", ".join(pairs) + " }"
    return '""'

def serialize_to_toml_string(carrier_id_rules, cs_dict):
    """Serialize carrier ID rules and settings to TOML."""
    out = []
    out.append("# Compiled automatically from CarrierSettings.pb overlays via Gemini")
    out.append("")

    # 1. Rules: [[carrier_id]]
    for r in carrier_id_rules:
        out.append("[[carrier_id]]")
        for key in (
            'mcc_mnc',
            'spn',
            'imsi_prefix_xpattern',
            'gid1',
            'gid2',
            'plmn',
            'device_configuration',
            'carrier_id',
        ):
            if key in r:
                val = r[key]
                if isinstance(val, str):
                    escaped = val.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')
                    out.append(f'{key} = "{escaped}"')
                elif isinstance(val, int):
                    out.append(f'{key} = {val}')
        out.append("")

    # 2. Settings version: [settings]
    out.append("[settings]")
    out.append(f'version = {cs_dict.get("version", 0)}')
    out.append("")

    # 3. APNs: [[settings.apns.apn]]
    apns = cs_dict.get('apns', [])
    if apns:
        for apn in apns:
            out.append("[[settings.apns.apn]]")
            for k in sorted(apn.keys()):
                v = apn[k]
                if isinstance(v, str):
                    escaped = v.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n').replace('\r', '\\r')
                    out.append(f'{k} = "{escaped}"')
                elif isinstance(v, bool):
                    out.append(f'{k} = {"true" if v else "false"}')
                elif isinstance(v, int):
                    out.append(f'{k} = {v}')
                elif isinstance(v, list):
                    def _esc_toml(item: str) -> str:
                        return item.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

                    elem_strs = [f'"{_esc_toml(x)}"' for x in v]
                    out.append(f'{k} = [ {", ".join(elem_strs)} ]')
            out.append("")

    # 4. Configs: [settings.config] and nested blocks
    configs = cs_dict.get('configs', {})
    if configs:
        flat_configs = {}
        nested_configs = {}
        for key, val in configs.items():
            if isinstance(val, dict):
                nested_configs[key] = val
            else:
                flat_configs[key] = val

        if flat_configs:
            out.append("[settings.config]")
            for key in sorted(flat_configs.keys()):
                val = flat_configs[key]
                out.append(f"{key} = {format_toml_value(val)}")
            out.append("")

        for section_key in sorted(nested_configs.keys()):
            out.append(f"[settings.config.{section_key}]")
            section_data = nested_configs[section_key]
            for key in sorted(section_data.keys()):
                val = section_data[key]
                out.append(f"{key} = {format_toml_value(val)}")
            out.append("")

    return "\n".join(out)

def parse_carrier_id(data):
    """Parse one carrier identification rule."""
    fields = parse_protobuf_carrier(data)
    rule = {}
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            rule['mcc_mnc'] = val.decode('utf-8', errors='ignore')
        elif fnum == 2 and ftype == 'length_delimited':
            rule['spn'] = val.decode('utf-8', errors='ignore')
        elif fnum == 3 and ftype == 'length_delimited':
            rule['imsi_prefix_xpattern'] = val.decode('utf-8', errors='ignore')
        elif fnum == 4 and ftype == 'length_delimited':
            rule['gid1'] = val.decode('utf-8', errors='ignore')
        elif fnum == 5 and ftype == 'length_delimited':
            rule['gid2'] = val.decode('utf-8', errors='ignore')
        elif fnum == 6 and ftype == 'length_delimited':
            rule['plmn'] = val.decode('utf-8', errors='ignore')
        elif fnum == 7 and ftype == 'length_delimited':
            rule['device_configuration'] = val.decode('utf-8', errors='ignore')
        elif fnum == 8 and ftype == 'varint':
            rule['carrier_id'] = val
    return rule

def parse_carrier_map(data):
    """Parse a carrier name and its identification rules."""
    fields = parse_protobuf_carrier(data)
    name = ""
    ids = []
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            name = val.decode('utf-8', errors='ignore')
        elif fnum == 2 and ftype == 'length_delimited':
            ids.append(parse_carrier_id(val))
    return name, ids

def load_carrier_list(path):
    """Load carrier identification rules from a Protobuf file."""
    if not os.path.exists(path):
        return {}
    with open(path, 'rb') as f:
        data = f.read()
    fields = parse_protobuf_carrier(data)
    rules = {}
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            name, ids = parse_carrier_map(val)
            if name:
                if name not in rules:
                    rules[name] = []
                rules[name].extend(ids)
    return rules

def decode_pb_to_toml_native(pb_data, carrier_list_rules=None):
    """Decode native carrier settings Protobuf data to TOML."""
    fields = parse_protobuf_carrier(pb_data)
    cs_dict = {}
    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'length_delimited':
            cs_dict['canonical_name'] = val.decode('utf-8', errors='ignore')
        elif fnum == 2 and ftype == 'varint':
            cs_dict['version'] = val
        elif fnum == 3 and ftype == 'length_delimited':
            cs_dict['apns'] = parse_carrier_apns(val)
        elif fnum == 4 and ftype == 'length_delimited':
            cs_dict['configs'] = build_config_dict(parse_carrier_config(val))

    name = cs_dict.get('canonical_name', '')
    rules = []
    if carrier_list_rules and name in carrier_list_rules:
        rules = carrier_list_rules[name]

    return name, serialize_to_toml_string(rules, cs_dict)

def _decode_carrier_settings_from_fs(
    fs: PartitionFS,
    info: dict,
    countries: list[str],
    out_base_dir: str,
) -> int:
    """Extracts and decodes CarrierSettings protobufs from any PartitionFS reader."""
    target_dir = os.path.join(out_base_dir, info['dir_name'], 'carrier_settings', info['device_dir'])
    cs_dir = None
    for candidate in ('/etc/CarrierSettings', '/CarrierSettings'):
        if fs.exists(candidate):
            cs_dir = candidate
            break

    if not cs_dir:
        print("CarrierSettings directory not found in product partition.")
        return 0

    os.makedirs(target_dir, exist_ok=True)
    extracted_count = 0

    for entry_name in fs.listdir(cs_dir):
        is_target = False
        if entry_name in ('carrier_list.pb', 'default.pb', 'others.pb'):
            is_target = True
        elif 'all' in countries:
            is_target = entry_name.endswith('.pb')
        else:
            for country in countries:
                if entry_name.endswith(f'_{country.lower()}.pb'):
                    is_target = True
                    break

        if not is_target:
            continue

        try:
            data = fs.read_file(f"{cs_dir}/{entry_name}")
            out_filepath = os.path.join(target_dir, entry_name)
            if os.path.exists(out_filepath):
                try:
                    with open(out_filepath, 'rb') as old_f:
                        if old_f.read() == data:
                            continue
                except OSError:
                    pass
            with open(out_filepath, 'wb') as out_f:
                out_f.write(data)
            print(f"  Extracted: {entry_name} ({len(data)} bytes)")
            extracted_count += 1
        except Exception as file_err:
            print(f"  Failed to extract {entry_name}: {file_err}")

    print(
        f"Successfully extracted {extracted_count} carrier setting file(s) to: {target_dir}"
    )
    redecode_carrier_settings_dir(target_dir)
    return extracted_count


def redecode_carrier_settings_dir(target_dir: str) -> int:
    """Re-decodes all local ``.pb`` carrier setting files in ``target_dir`` into ``toml/``."""
    carrier_list_pb = os.path.join(target_dir, "carrier_list.pb")
    rules = {}
    if os.path.exists(carrier_list_pb):
        try:
            rules = load_carrier_list(carrier_list_pb)
            print("Loaded carrier match rules from carrier_list.pb")
        except Exception as e:
            print(f"Warning: Failed to parse carrier_list.pb for rules: {e}")

    toml_dir = os.path.join(target_dir, "toml")
    os.makedirs(toml_dir, exist_ok=True)

    pb_files = sorted(glob.glob(os.path.join(target_dir, "*.pb")))
    decoded_count = 0
    for pb_file in pb_files:
        basename = os.path.basename(pb_file)
        if basename == "carrier_list.pb":
            continue
        try:
            with open(pb_file, 'rb') as f:
                pb_data = f.read()
            name, toml_str = decode_pb_to_toml_native(pb_data, rules)
            if not name:
                name = basename.replace('.pb', '')
            toml_path = os.path.join(toml_dir, f"{name}.toml")
            with open(toml_path, 'w', encoding='utf-8') as out_toml:
                out_toml.write(toml_str)
            decoded_count += 1
        except Exception as dec_err:
            print(f"  Failed to decode {basename} natively: {dec_err}")
    print(f"Natively decoded {decoded_count} carrier configuration(s) to TOML in: {toml_dir}")
    return decoded_count


def extract_carrier_settings(
    fz,
    countries,
    out_base_dir,
    *,
    image_info=None,
    archive=None,
):
    """Extract carrier settings files from a factory ZIP, OTA ZIP, or HTTPS OTA URL."""
    info = image_info or parse_image_name(fz)
    if not info:
        print(f"\nSkipping {fz}: Could not parse info from filename.")
        return

    print(f"\n================ Processing {info['device']} (Codename: {info['codename']}) ================")
    if info['build_id']:
        print(f"Build ID: {info['build_id']}")
    print(f"Target Directory: {os.path.join(info['dir_name'], 'carrier_settings', info['device_dir'])}")

    if archive is not None or is_ota_source(fz):
        ota = archive or open_source_archive(fz)
        stream = ota.open_partition_stream('product')
        fs = open_partition_fs(stream)
        try:
            _decode_carrier_settings_from_fs(fs, info, countries, out_base_dir)
            bytes_mb = ota.source.bytes_downloaded / 1e6
            print(f"  OTA stream type={fs.fs_type}, cumulative download={bytes_mb:.2f} MB")
        finally:
            fs.close()
        return

    if not os.path.exists(fz):
        print(f"Error: Factory zip file '{fz}' does not exist.")
        return

    temp_img_path = f"temp_product_{info['codename']}.img"
    temp_dir = f"temp_product_extracted_{info['codename']}"

    try:
        if not extract_partition_to_directory(fz, info['codename'], 'product.img', temp_img_path, temp_dir):
            print(f"Failed to extract product.img from {fz}")
            return

        cs_dir = None
        for candidate in [
            os.path.join(temp_dir, 'etc', 'CarrierSettings'),
            os.path.join(temp_dir, 'CarrierSettings'),
        ]:
            if os.path.exists(candidate):
                cs_dir = candidate
                break

        if not cs_dir:
            print("CarrierSettings directory not found in product.img.")
            return

        target_dir = os.path.join(out_base_dir, info['dir_name'], 'carrier_settings', info['device_dir'])
        os.makedirs(target_dir, exist_ok=True)
        extracted_count = 0

        for entry_name in os.listdir(cs_dir):
            if entry_name in ('.', '..'):
                continue

            is_target = False
            if entry_name in ('carrier_list.pb', 'default.pb', 'others.pb'):
                is_target = True
            elif 'all' in countries:
                is_target = entry_name.endswith('.pb')
            else:
                for country in countries:
                    if entry_name.endswith(f'_{country.lower()}.pb'):
                        is_target = True
                        break

            if is_target:
                try:
                    src_file = os.path.join(cs_dir, entry_name)
                    with open(src_file, 'rb') as in_f:
                        data = in_f.read()

                    out_filepath = os.path.join(target_dir, entry_name)
                    if os.path.exists(out_filepath):
                        try:
                            with open(out_filepath, 'rb') as old_f:
                                if old_f.read() == data:
                                    continue
                        except OSError:
                            pass
                    with open(out_filepath, 'wb') as out_f:
                        out_f.write(data)
                    print(f"  Extracted: {entry_name} ({len(data)} bytes)")
                    extracted_count += 1
                except Exception as file_err:
                    print(f"  Failed to extract {entry_name}: {file_err}")

        print(
        f"Successfully extracted {extracted_count} carrier setting file(s) to: {target_dir}"
    )

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.exists(temp_img_path):
            os.remove(temp_img_path)

    redecode_carrier_settings_dir(
        os.path.join(out_base_dir, info['dir_name'], 'carrier_settings', info['device_dir'])
    )


def dump_db_info(db_path):
    """Print an overview and sample rows from a modem database."""
    print(f"\n--- Overview of {os.path.basename(db_path)} ---")
    try:
        conn = sqlite3.connect(db_path)
        cursor = conn.cursor()

        cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
        tables = [row[0] for row in cursor.fetchall()]
        print(f"Tables found ({len(tables)}): {', '.join(tables)}")

        for table in tables:
            cursor.execute(f"SELECT COUNT(*) FROM [{table}]")
            count = cursor.fetchone()[0]
            print(f"  Table '{table}': {count} rows")

            if table in (
                'regional_fallback',
                'carrier_policy',
                'policy',
                'main',
                'fallback',
            ):
                cursor.execute(f"PRAGMA table_info([{table}])")
                cols = [col[1] for col in cursor.fetchall()]
                print(f"    Columns: {cols}")
                cursor.execute(f"SELECT * FROM [{table}] LIMIT 3")
                rows = cursor.fetchall()
                for row in rows:
                    print(f"    Sample: {row}")

        conn.close()
    except Exception as e:
        print(f"Error reading SQLite database: {e}")

def _load_modem_bundle_from_fs(modem_fs: PartitionFS) -> bytes | None:
    """Reads and decompresses ``/images/<modem_build>/md/modem-bundle.img.gz`` from a modem FS."""
    if not modem_fs.exists('/images'):
        return None
    dirs = [d for d in modem_fs.listdir('/images') if d != 'default']
    if not dirs:
        dirs = modem_fs.listdir('/images')
    for d_name in dirs:
        cand = f'/images/{d_name}/md/modem-bundle.img.gz'
        if modem_fs.exists(cand):
            gz_bytes = modem_fs.read_file(cand)
            return gzip.decompress(gz_bytes)
    return None


def _load_modem_bundle_from_ota(ota: OtaArchive) -> bytes | None:
    """Streams ``modem-bundle.img.gz`` from an OTA archive's ``modem`` partition if present."""
    if 'modem' not in ota.partitions:
        return None
    try:
        m_stream = ota.open_partition_stream('modem')
        m_fs = open_partition_fs(m_stream)
        try:
            raw_md = _load_modem_bundle_from_fs(m_fs)
            if raw_md:
                print(f"  Streamed MediaTek modem-bundle.img ({len(raw_md) / 1e6:.1f} MB decompressed) from OTA")
            return raw_md
        finally:
            m_fs.close()
    except Exception as exc:
        print(f"  Warning: Could not stream modem-bundle.img.gz from OTA: {exc}")
        return None


def _load_modem_bundle_from_factory_zip(fz_path: str) -> bytes | None:
    """Extracts and decompresses ``modem-bundle.img.gz`` from a factory ZIP's ``radio-*.img``."""
    try:
        with zipfile.ZipFile(fz_path) as zf:
            radio_entries = [
                n for n in zf.namelist()
                if os.path.basename(n).startswith('radio-') and n.endswith('.img')
            ]
            if not radio_entries:
                return None
            with zf.open(radio_entries[0]) as rf:
                radio_bytes = rf.read()
        import io

        m_fs = open_partition_fs(io.BytesIO(radio_bytes))
        try:
            raw_md = _load_modem_bundle_from_fs(m_fs)
            if raw_md:
                print(f"  Loaded MediaTek modem-bundle.img ({len(raw_md) / 1e6:.1f} MB decompressed) from factory ZIP")
            return raw_md
        finally:
            m_fs.close()
    except Exception as exc:
        print(f"  Warning: Could not load modem-bundle.img.gz from factory ZIP: {exc}")
        return None


def _extract_modem_config_from_fs(
    fs: PartitionFS,
    info: dict,
    out_base_dir: str,
    *,
    modem_bundle_bytes: bytes | None = None,
) -> None:
    """Extracts Shannon cfg.db or MediaTek mdota manifest (+ DRDI combos) from an open vendor FS."""
    for candidate in ('/firmware/carrierconfig/cfg.db', '/etc/carrierconfig/cfg.db', '/carrierconfig/cfg.db'):
        if fs.exists(candidate):
            data = fs.read_file(candidate)
            target_dir = os.path.join(out_base_dir, info['dir_name'], 'cfg_db', info['device_dir'])
            os.makedirs(target_dir, exist_ok=True)
            out_filepath = os.path.join(target_dir, 'cfg.db')
            with open(out_filepath, 'wb') as out_f:
                out_f.write(data)
            print(f"Successfully extracted Shannon modem DB: {candidate} ({len(data)} bytes) to {out_filepath}")
            dump_db_info(out_filepath)
            return

    for candidate in ('/etc/mdota/custom', '/mdota/custom'):
        if fs.exists(candidate):
            files_map: dict[str, bytes] = {}
            for fname in fs.listdir(candidate):
                if fname.startswith('carrier_config_') or fname.lower().endswith(
                    ('.mcfnwota', '.mcfopota', '.mcfota')
                ):
                    files_map[fname] = fs.read_file(f"{candidate}/{fname}")

            mdota_root = os.path.join(out_base_dir, info['dir_name'], 'mdota')
            os.makedirs(mdota_root, exist_ok=True)
            manifest = build_mdota_manifest(
                files_map,
                device_name=info['device'],
                codename=info['codename'],
                modem_bundle_bytes=modem_bundle_bytes,
            )
            manifest_path = os.path.join(mdota_root, 'mdota_manifest.toml')
            with open(manifest_path, 'w', encoding='utf-8') as mf:
                mf.write(serialize_mdota_manifest_toml(manifest))
            md_written = 0
            if manifest.get('drdi_decoded'):
                md_written = write_mdota_markdown_sheets(manifest, os.path.join(mdota_root, 'markdown'))
            print(
                f"Wrote verified MediaTek mdota manifest ({manifest['total_mcf_files']} MCF files, "
                f"build={manifest['modem_build']}, drdi_decoded={manifest.get('drdi_decoded')}, "
                f"sheets={md_written}) to {manifest_path}"
            )
            return

    print(f"Warning: No modem config (cfg.db or mdota) found in vendor partition for {info['device']}.")


def extract_cfg_db(fz, out_base_dir, *, image_info=None, archive=None):
    """Extract the modem configuration database (Shannon cfg.db or MediaTek mdota manifest)."""
    info = image_info or parse_image_name(fz)
    if not info:
        print(f"\nSkipping {fz}: Could not parse info from filename.")
        return

    print(f"\n================ Processing {info['device']} (Codename: {info['codename']}) ================")
    if info['build_id']:
        print(f"Build ID: {info['build_id']}")

    modem_fam = get_modem_family(info['codename'])
    if archive is not None or is_ota_source(fz):
        ota = archive or open_source_archive(fz)
        stream = ota.open_partition_stream('vendor')
        fs = open_partition_fs(stream)
        try:
            modem_bundle = _load_modem_bundle_from_ota(ota) if modem_fam == MODEM_MEDIATEK_M90 else None
            _extract_modem_config_from_fs(fs, info, out_base_dir, modem_bundle_bytes=modem_bundle)
        finally:
            fs.close()
        return

    if not os.path.exists(fz):
        print(f"Error: Factory zip file '{fz}' does not exist.")
        return

    temp_img_path = f"temp_vendor_{info['codename']}.img"
    temp_dir = f"temp_vendor_extracted_{info['codename']}"

    try:
        if not extract_partition_to_directory(fz, info['codename'], 'vendor.img', temp_img_path, temp_dir):
            print(f"Failed to extract vendor.img from {fz}")
            return

        cfg_db_path = None
        for candidate in [
            os.path.join(temp_dir, 'firmware', 'carrierconfig', 'cfg.db'),
            os.path.join(temp_dir, 'etc', 'carrierconfig', 'cfg.db'),
            os.path.join(temp_dir, 'carrierconfig', 'cfg.db'),
        ]:
            if os.path.exists(candidate):
                cfg_db_path = candidate
                break

        if cfg_db_path:
            with open(cfg_db_path, 'rb') as f:
                data = f.read()

            target_dir = os.path.join(out_base_dir, info['dir_name'], 'cfg_db', info['device_dir'])
            os.makedirs(target_dir, exist_ok=True)
            out_filepath = os.path.join(target_dir, 'cfg.db')
            with open(out_filepath, 'wb') as out_f:
                out_f.write(data)
            print(f"Successfully extracted Shannon modem DB: {cfg_db_path} ({len(data)} bytes) to {out_filepath}")
            dump_db_info(out_filepath)
            return

        mdota_path = None
        for candidate in [
            os.path.join(temp_dir, 'etc', 'mdota', 'custom'),
            os.path.join(temp_dir, 'mdota', 'custom'),
        ]:
            if os.path.exists(candidate):
                mdota_path = candidate
                break

        if mdota_path:
            files_map: dict[str, bytes] = {}
            for file in sorted(os.listdir(mdota_path)):
                src_p = os.path.join(mdota_path, file)
                if os.path.isfile(src_p) and (
                    file.startswith('carrier_config_') or file.lower().endswith(('.mcfnwota', '.mcfopota', '.mcfota'))
                ):
                    with open(src_p, 'rb') as rf:
                        files_map[file] = rf.read()
            modem_bundle = _load_modem_bundle_from_factory_zip(fz) if modem_fam == MODEM_MEDIATEK_M90 else None
            mdota_root = os.path.join(out_base_dir, info['dir_name'], 'mdota')
            os.makedirs(mdota_root, exist_ok=True)
            manifest = build_mdota_manifest(
                files_map,
                device_name=info['device'],
                codename=info['codename'],
                modem_bundle_bytes=modem_bundle,
            )
            manifest_path = os.path.join(mdota_root, 'mdota_manifest.toml')
            with open(manifest_path, 'w', encoding='utf-8') as mf:
                mf.write(serialize_mdota_manifest_toml(manifest))
            md_written = 0
            if manifest.get('drdi_decoded'):
                md_written = write_mdota_markdown_sheets(manifest, os.path.join(mdota_root, 'markdown'))
            print(
                f"Wrote verified MediaTek mdota manifest "
                f"({manifest['total_mcf_files']} MCF files, drdi_decoded={manifest.get('drdi_decoded')}, "
                f"sheets={md_written}) to {manifest_path}"
            )
            return

        print(f"Warning: No modem config (cfg.db or mdota) found in vendor.img for {info['device']}.")

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.exists(temp_img_path):
            os.remove(temp_img_path)


# SECTION 4: UE CAPABILITY EXTRACTOR & HELPERS
# ==============================================================================

# Country code to carrier profile suffix list mapping
COUNTRY_TO_SUFFIX = {
    'gb': ['_uk', 'ee'],
    'uk': ['_uk', 'ee'],
    'us': [
        '_us',
        '_vzw',
        '_att',
        '_tmo',
        'charter',
        'comcast',
        'visible',
        'xfinity',
        'firstnet',
    ],
    'de': ['_de', '_dtag', '_vf', '_o2', '1and1', 'alditalk'],
    'fr': ['_fr', '_orange', '_sfr', '_bouygues', '_free', 'coriolis'],
    'jp': ['_jp', '_sbm', '_dcm', '_kddi', 'rakuten'],
    'au': ['_au', '_telstra', '_optus', '_vha'],
    'ca': [
        '_ca',
        '_rogers',
        '_bell',
        '_telus',
        'koodo',
        'fizz',
        'videotron',
        'sasktel',
        'freedom',
    ],
}

def parse_featureset(fields):
    """Parse a decoded UE capability feature set."""
    fs = {
        'mimo': 1,
        'qam': 1,
        'bw': 0,
        'scs': 2,
        '90mhz': 0,
        'cc': 1
    }
    for fnum, ftype, val in fields:
        if fnum == 1:
            fs['mimo'] = val
        elif fnum == 2:
            fs['qam'] = val
        elif fnum == 3:
            fs['bw'] = val
        elif fnum == 4:
            fs['scs'] = val
        elif fnum == 5:
            fs['90mhz'] = val
        elif fnum == 6:
            fs['cc'] = val
    return fs

def format_fs_dl_txt(fs):
    """Format a downlink feature set as text."""
    mimo = f"{fs['mimo']}x{fs['mimo']}" if fs['mimo'] in (1,2,4,8) else f"{fs['mimo']} layers"
    qam = "QAM256" if fs['qam'] == 2 else "QAM64"
    scs = "30kHz" if fs['scs'] == 1 else "15kHz"
    m90 = "90MHz: Y" if fs['90mhz'] == 1 else "90MHz: N"
    return f"{scs}, {mimo}, {fs['bw']} MHz, {qam}, {m90}"

def format_fs_ul_txt(fs):
    """Format an uplink feature set as text."""
    ul_mimo_str = "Yes" if fs['mimo'] > 1 else "No"
    qam = "QAM256" if fs['qam'] == 2 else "QAM64"
    scs = "30kHz" if fs['scs'] == 1 else "15kHz"
    m90 = "90MHz: Y" if fs['90mhz'] == 1 else "90MHz: N"
    return f"{scs}, ULMIMO: {ul_mimo_str}, {fs['bw']} MHz, {qam}, {m90}"

def _decode_packed_varints(buf: bytes) -> list[int]:
    """Decodes all unsigned base-128 varints packed inside ``buf``."""
    out: list[int] = []
    pos = 0
    while pos < len(buf):
        val, next_pos = parse_varint(buf, pos)
        if next_pos <= pos:
            break
        out.append(val)
        pos = next_pos
    return out


def parse_band_config(fields):
    """Parse a decoded UE capability band configuration including packed feature-set indices."""
    band_cfg = {
        'band': 0,
        'dl_bw_class': 0,
        'ul_bw_class': 0,
        'dl_fs_idx': 0,
        'ul_fs_idx': 0,
        'dl_fs_indices': [],
        'ul_fs_indices': [],
    }
    for fnum, ftype, val in fields:
        if fnum == 1:
            band_cfg['band'] = val
        elif fnum == 2 and ftype == 'varint':
            band_cfg['dl_bw_class'] = val
        elif fnum == 3 and ftype == 'varint':
            band_cfg['ul_bw_class'] = val
        elif fnum == 6 and ftype == 'length_delimited' and len(val) > 0:
            indices = _decode_packed_varints(val)
            band_cfg['dl_fs_indices'] = indices
            band_cfg['dl_fs_idx'] = indices[0] if indices else 0
        elif fnum == 7 and ftype == 'length_delimited' and len(val) > 0:
            indices = _decode_packed_varints(val)
            band_cfg['ul_fs_indices'] = indices
            band_cfg['ul_fs_idx'] = indices[0] if indices else 0
    return band_cfg

def decode_uecap_to_toml(pb_data, out_path):
    """Decode UE capability protobuf data to a TOML file."""
    fields = parse_protobuf_uecap(pb_data)
    version = None
    carrier_id = None
    dl_feature_sets = []
    ul_feature_sets = []
    combos = []

    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'varint':
            version = val
        elif fnum == 2 and ftype == 'varint':
            carrier_id = val
        elif fnum == 6 and ftype == 'length_delimited':
            dl_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 7 and ftype == 'length_delimited':
            ul_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 3 and ftype == 'length_delimited':
            combo_fields = parse_protobuf_uecap(val)
            combo_info = None
            band_params = []

            for cfnum, cftype, cval in combo_fields:
                if cfnum == 1 and cftype == 'length_delimited':
                    combo_info = parse_protobuf_uecap(cval)
                elif cfnum == 2 and cftype == 'length_delimited':
                    bp_fields = parse_protobuf_uecap(cval)
                    configs_in_bp = []
                    bcs_mask = 0
                    for bpnum, bptype, bpval in bp_fields:
                        if bpnum == 1 and bptype == 'length_delimited':
                            configs_in_bp.append(parse_band_config(parse_protobuf_uecap(bpval)))
                        elif bpnum == 2 and bptype == 'varint':
                            bcs_mask = bpval
                    band_params.append((configs_in_bp, bcs_mask))
            combos.append((combo_info, band_params))

    with open(out_path, 'w') as out_f:
        out_f.write(f"version = {version if version is not None else 0}\n")
        out_f.write(f"carrier_id = {carrier_id if carrier_id is not None else 0}\n\n")

        for i, fs in enumerate(dl_feature_sets):
            mimo = f'"{fs["mimo"]}x{fs["mimo"]}"' if fs['mimo'] in (1,2,4,8) else f'"{fs["mimo"]} layers"'
            qam = '"QAM256"' if fs['qam'] == 2 else '"QAM64"'
            scs = '"30kHz"' if fs['scs'] == 1 else '"15kHz"'
            m90 = "true" if fs['90mhz'] == 1 else "false"
            out_f.write("[[dl_feature_set]]\n")
            out_f.write(f"id = {i+1}\n")
            out_f.write(f"mimo = {mimo}\n")
            out_f.write(f"qam = {qam}\n")
            out_f.write(f"bw = {fs['bw']}\n")
            out_f.write(f"scs = {scs}\n")
            out_f.write(f"m90 = {m90}\n\n")

        for i, fs in enumerate(ul_feature_sets):
            ul_mimo = "true" if fs['mimo'] > 1 else "false"
            qam = '"QAM256"' if fs['qam'] == 2 else '"QAM64"'
            scs = '"30kHz"' if fs['scs'] == 1 else '"15kHz"'
            m90 = "true" if fs['90mhz'] == 1 else "false"
            out_f.write("[[ul_feature_set]]\n")
            out_f.write(f"id = {i+1}\n")
            out_f.write(f"ul_mimo = {ul_mimo}\n")
            out_f.write(f"qam = {qam}\n")
            out_f.write(f"bw = {fs['bw']}\n")
            out_f.write(f"scs = {scs}\n")
            out_f.write(f"m90 = {m90}\n\n")

        for combo_idx, (info, band_params) in enumerate(combos):
            info_dict = {}
            if info:
                for fnum, ftype, val in info:
                    info_dict[f"tag_{fnum}"] = val
            info_str = ", ".join(f"{k} = {v}" for k, v in info_dict.items())

            out_f.write("[[combo]]\n")
            out_f.write(f"id = {combo_idx+1}\n")
            out_f.write(f"info = {{ {info_str} }}\n")

            for bp_idx, (bp_configs, bcs_mask) in enumerate(band_params):
                out_f.write("  [[combo.variant]]\n")
                out_f.write(f"  bcs_mask = {bcs_mask}\n")
                for bc in bp_configs:
                    raw_band = bc['band']
                    band_num = raw_band - 10000 if raw_band > 10000 else raw_band

                    out_f.write("    [[combo.variant.band]]\n")
                    out_f.write(f'    name = "{band_num}"\n')
                    out_f.write(f"    dl_fs = {bc['dl_fs_idx']}\n")
                    out_f.write(f"    ul_fs = {bc['ul_fs_idx']}\n")
            out_f.write("\n")

def decode_uecap_to_text(pb_data, out_path):
    """Decode UE capability protobuf data to a text file."""
    fields = parse_protobuf_uecap(pb_data)
    version = None
    carrier_id = None
    dl_feature_sets = []
    ul_feature_sets = []
    combos = []

    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'varint':
            version = val
        elif fnum == 2 and ftype == 'varint':
            carrier_id = val
        elif fnum == 6 and ftype == 'length_delimited':
            dl_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 7 and ftype == 'length_delimited':
            ul_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 3 and ftype == 'length_delimited':
            combo_fields = parse_protobuf_uecap(val)
            combo_info = None
            band_params = []

            for cfnum, cftype, cval in combo_fields:
                if cfnum == 1 and cftype == 'length_delimited':
                    combo_info = parse_protobuf_uecap(cval)
                elif cfnum == 2 and cftype == 'length_delimited':
                    bp_fields = parse_protobuf_uecap(cval)
                    configs_in_bp = []
                    bcs_mask = 0
                    for bpnum, bptype, bpval in bp_fields:
                        if bpnum == 1 and bptype == 'length_delimited':
                            configs_in_bp.append(parse_band_config(parse_protobuf_uecap(bpval)))
                        elif bpnum == 2 and bptype == 'varint':
                            bcs_mask = bpval
                    band_params.append((configs_in_bp, bcs_mask))
            combos.append((combo_info, band_params))

    with open(out_path, 'w') as out_f:
        out_f.write(f"VERSION: {version}\n")
        out_f.write(f"CARRIER ID: {carrier_id}\n\n")

        out_f.write("=== DOWNLINK FEATURE SETS ===\n")
        for i, fs in enumerate(dl_feature_sets):
            out_f.write(f"  DL FeatureSet #{i+1}: {format_fs_dl_txt(fs)}  (Raw: {fs})\n")
        out_f.write("\n")

        out_f.write("=== UPLINK FEATURE SETS ===\n")
        for i, fs in enumerate(ul_feature_sets):
            out_f.write(f"  UL FeatureSet #{i+1}: {format_fs_ul_txt(fs)}  (Raw: {fs})\n")
        out_f.write("\n")

        out_f.write("=== BAND COMBINATIONS ===\n")
        for combo_idx, (info, band_params) in enumerate(combos):
            info_str = ", ".join(f"tag_{fnum}={val}" for fnum, ftype, val in info) if info else "None"
            out_f.write(f"Combo #{combo_idx+1} [Info: {info_str}]:\n")

            for bp_idx, (bp_configs, bcs_mask) in enumerate(band_params):
                out_f.write(f"  Variant #{bp_idx+1} (BCS Mask: {bcs_mask}):\n")
                for bc in bp_configs:
                    raw_band = bc['band']
                    band_num = raw_band - 10000 if raw_band > 10000 else raw_band

                    dl_desc = ""
                    if bc['dl_fs_idx'] > 0 and bc['dl_fs_idx'] <= len(dl_feature_sets):
                        dl_desc = f"{bc['dl_fs_idx']}: {format_fs_dl_txt(dl_feature_sets[bc['dl_fs_idx']-1])}"
                    else:
                        dl_desc = f"DL Index {bc['dl_fs_idx']} (Unknown)"

                    ul_desc = ""
                    if bc['ul_fs_idx'] > 0:
                        if bc['ul_fs_idx'] <= len(ul_feature_sets):
                            ul_desc = f"{bc['ul_fs_idx']}: {format_fs_ul_txt(ul_feature_sets[bc['ul_fs_idx']-1])}"
                        else:
                            ul_desc = f"UL Index {bc['ul_fs_idx']} (Unknown)"
                    else:
                        ul_desc = "No Uplink"

                    out_f.write(f"    - Band {band_num}:\n")
                    out_f.write(f"        DL: {dl_desc}\n")
                    out_f.write(f"        UL: {ul_desc}\n")
            out_f.write("\n")

def get_band_label(raw_band):
    """Return the label and metadata for a raw band number."""
    is_nr = raw_band > 10000
    num = raw_band - 10000 if is_nr else raw_band
    prefix = 'n' if is_nr else 'B'
    return f"{prefix}{num}", is_nr, num

def sort_band_labels(labels):
    """Sort band labels by radio type and band number."""
    parsed = []
    for label in labels:
        is_nr = label.startswith('n')
        num = int(label[1:])
        parsed.append((label, is_nr, num))
    parsed = sorted(parsed, key=lambda x: (x[1], x[2]))
    return [x[0] for x in parsed]

def device_matches_tier(device_model: str, tier: str) -> bool:
    """Verify whether a device model matches a hardware capability tier.

    Args:
        device_model: The user-friendly device model name (e.g. "Pixel 8 Pro").
        tier: The target capability tier description (e.g. "Flagship Pro").

    Returns:
        True if the device fits the hardware tier, False otherwise.
    """
    dm = device_model.lower()
    t = tier.lower()

    # A-series checks
    is_device_a = "a" in dm or "stallion" in dm or "tegu" in dm or "akita" in dm or "lynx" in dm or "bluejay" in dm
    is_tier_a = "a-series" in t or "mid-range" in t
    if is_device_a:
        return is_tier_a

    # Pro / Fold checks
    is_device_pro = (
        "pro" in dm
        or "fold" in dm
        or "grizzly" in dm
        or "yogi" in dm
        or "kodiak" in dm
        or "blazer" in dm
        or "mustang" in dm
        or "rango" in dm
        or "caiman" in dm
        or "komodo" in dm
        or "comet" in dm
        or "husky" in dm
        or "cheetah" in dm
        or "raven" in dm
        or "felix" in dm
    )
    is_tier_pro = "pro" in t or "flagship (standard & pro)" in t or "flagship" in t
    if is_device_pro:
        return is_tier_pro

    # Standard checks
    is_device_standard = (
        "cubs" in dm
        or "tokay" in dm
        or "shiba" in dm
        or "panther" in dm
        or "oriole" in dm
        or "redfin" in dm
        or ("pixel" in dm and not is_device_pro and not is_device_a)
    )
    is_tier_standard = "standard" in t or "flagship (standard & pro)" in t or "flagship" in t
    if is_device_standard:
        return is_tier_standard

    return False


# Low-frequency (<1 GHz) bands used to detect dual low-band carrier aggregation structurally.
_LOW_BANDS = frozenset(
    {
        "B5", "B8", "B12", "B13", "B14", "B17", "B18", "B19", "B20", "B26", "B28", "B29", "B71",
        "n5", "n8", "n12", "n14", "n20", "n26", "n28", "n71",
    }
)


def classify_uecap_profile(
    *,
    is_legacy_format: bool,
    max_dl_mimo: int,
    has_dual_low_band_ca: bool,
    has_band_40: bool,
    has_mmwave: bool,
    carrier: str = "",
) -> tuple[str, str]:
    """Classifies a Shannon UE capability profile using structural radio traits.

    Scoping rules strictly prevent Exynos Shannon profiles from ever being assigned
    to MediaTek Pixel 11 devices.

    Args:
        is_legacy_format: True for unhashed filenames (Exynos 5300 modem family).
        max_dl_mimo: Highest downlink MIMO layer count observed in NR feature sets.
        has_dual_low_band_ca: True if any combo aggregates two distinct sub-1GHz bands.
        has_band_40: True if LTE B40 or NR n40 is present in the profile.
        has_mmwave: True if any FR2 mmWave band (n257/n258/n260/n261) is present.
        carrier: Optional carrier prefix (e.g. ``'3_UK'``).

    Returns:
        Tuple ``(likely_device_models, hardware_tier_description)``.
    """
    if is_legacy_format:
        return (
            "Pixel 7, Pixel 7 Pro, Pixel 7a, Pixel 8, Pixel 8 Pro, Pixel 8a, Pixel 9a, Pixel Fold",
            "Shared profile (Exynos 5300 modem — Pixel 7/8 series, Pixel 9a, Pixel Fold)",
        )

    pro_devices = "Pixel 9 Pro, Pixel 9 Pro XL, Pixel 9 Pro Fold, Pixel 10 Pro, Pixel 10 Pro XL, Pixel 10 Pro Fold"
    standard_devices = "Pixel 9, Pixel 10"
    a_series_devices = "Pixel 10a"
    c_lower = carrier.lower()

    if max_dl_mimo >= 4:
        if has_mmwave:
            return (
                f"{pro_devices}, {standard_devices}",
                "Flagship mmWave SKU (4x4 MIMO, FR2 mmWave)",
            )
        if has_dual_low_band_ca:
            return (
                pro_devices,
                "Flagship Pro (Exynos 5400 — 4x4 MIMO & dual low-band CA)",
            )
        # Carriers like 3_UK ship a unified 4x4 flagship profile without a dual low-band split.
        if "3_uk" in c_lower or c_lower in ("3", "three"):
            return (
                f"{pro_devices}, {standard_devices}",
                "Flagship (Exynos 5400 — unified Standard & Pro 4x4 MIMO profile)",
            )
        return (
            standard_devices,
            "Standard Flagship (Exynos 5400 — 4x4 MIMO, no dual low-band CA)",
        )

    # 2x2 MIMO profiles (A-series / fallback SKUs)
    if has_band_40 or has_dual_low_band_ca:
        return (
            a_series_devices,
            "Mid-range A-series (Exynos 5400 — 2x2 MIMO, supports Band 40/regional bands)",
        )
    return (
        a_series_devices,
        "Basic A-series fallback (Exynos 5400 — 2x2 MIMO, lacks Band 40)",
    )


def guess_pixel_model(carrier, combos, device_model=None, is_legacy_format=False):
    """Backwards-compatible wrapper for legacy callers relying on combo counts."""
    if is_legacy_format:
        return classify_uecap_profile(
            is_legacy_format=True,
            max_dl_mimo=4,
            has_dual_low_band_ca=False,
            has_band_40=True,
            has_mmwave=False,
            carrier=carrier,
        )
    c_lower = carrier.lower()
    if c_lower == "3_uk":
        return classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=4 if combos >= 150 else 2,
            has_dual_low_band_ca=False,
            has_band_40=combos >= 120,
            has_mmwave=False,
            carrier=carrier,
        )
    if combos >= 460 and c_lower != "ee":
        return classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=4,
            has_dual_low_band_ca=True,
            has_band_40=True,
            has_mmwave=False,
            carrier=carrier,
        )
    if combos >= 400:
        return classify_uecap_profile(
            is_legacy_format=False,
            max_dl_mimo=4,
            has_dual_low_band_ca=False,
            has_band_40=True,
            has_mmwave=False,
            carrier=carrier,
        )
    return classify_uecap_profile(
        is_legacy_format=False,
        max_dl_mimo=2,
        has_dual_low_band_ca=False,
        has_band_40=combos >= 200,
        has_mmwave=False,
        carrier=carrier,
    )

def decode_uecap_to_markdown(pb_data, out_path, device_model=None):
    """Decode UE capability protobuf data to a Markdown file."""
    fields = parse_protobuf_uecap(pb_data)
    version = None
    carrier_id = None
    dl_feature_sets = []
    ul_feature_sets = []
    combos = []

    for fnum, ftype, val in fields:
        if fnum == 1 and ftype == 'varint':
            version = val
        elif fnum == 2 and ftype == 'varint':
            carrier_id = val
        elif fnum == 6 and ftype == 'length_delimited':
            dl_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 7 and ftype == 'length_delimited':
            ul_feature_sets.append(parse_featureset(parse_protobuf_uecap(val)))
        elif fnum == 3 and ftype == 'length_delimited':
            combo_fields = parse_protobuf_uecap(val)
            combo_info = None
            band_params = []

            for cfnum, cftype, cval in combo_fields:
                if cfnum == 1 and cftype == 'length_delimited':
                    combo_info = parse_protobuf_uecap(cval)
                elif cfnum == 2 and cftype == 'length_delimited':
                    bp_fields = parse_protobuf_uecap(cval)
                    configs_in_bp = []
                    bcs_mask = 0
                    for bpnum, bptype, bpval in bp_fields:
                        if bpnum == 1 and bptype == 'length_delimited':
                            configs_in_bp.append(parse_band_config(parse_protobuf_uecap(bpval)))
                        elif bpnum == 2 and bptype == 'varint':
                            bcs_mask = bpval
                    band_params.append((configs_in_bp, bcs_mask))
            combos.append((combo_info, band_params))

    unique_bands = set()
    max_dl_mimo = 1
    max_ul_mimo = 1
    max_dl_qam = 1
    max_ul_qam = 1

    for fs in dl_feature_sets:
        if fs['mimo'] > max_dl_mimo:
            max_dl_mimo = fs['mimo']
        if fs['qam'] > max_dl_qam:
            max_dl_qam = fs['qam']
    for fs in ul_feature_sets:
        if fs['mimo'] > max_ul_mimo:
            max_ul_mimo = fs['mimo']
        if fs['qam'] > max_ul_qam:
            max_ul_qam = fs['qam']

    band_details = {}

    for combo_info, band_params in combos:
        for bp_configs, bcs_mask in band_params:
            for bc in bp_configs:
                raw_band = bc['band']
                label, is_nr, num = get_band_label(raw_band)
                unique_bands.add(label)

                dl_fs_idx = bc['dl_fs_idx']
                ul_fs_idx = bc['ul_fs_idx']

                if label not in band_details:
                    band_details[label] = {
                        'is_nr': is_nr,
                        'num': num,
                        'dl_mimo': 0,
                        'dl_qam': 0,
                        'dl_bw': 0,
                        'ul_mimo': 0,
                        'ul_qam': 0,
                        'ul_bw': 0,
                        'has_dl_fs': False,
                        'has_ul_fs': False,
                        'max_dl_bw_class': 0,
                        'max_ul_bw_class': 0,
                    }

                if bc.get('dl_bw_class', 0) > band_details[label]['max_dl_bw_class']:
                    band_details[label]['max_dl_bw_class'] = bc['dl_bw_class']
                if bc.get('ul_bw_class', 0) > band_details[label]['max_ul_bw_class']:
                    band_details[label]['max_ul_bw_class'] = bc['ul_bw_class']

                for idx_val in (bc.get('dl_fs_indices') or ([dl_fs_idx] if dl_fs_idx > 0 else [])):
                    if 0 < idx_val <= len(dl_feature_sets):
                        fs = dl_feature_sets[idx_val - 1]
                        band_details[label]['has_dl_fs'] = True
                        band_details[label]['dl_mimo'] = max(band_details[label]['dl_mimo'], fs['mimo'])
                        band_details[label]['dl_qam'] = max(band_details[label]['dl_qam'], fs['qam'])
                        band_details[label]['dl_bw'] = max(band_details[label]['dl_bw'], fs['bw'])

                for idx_val in (bc.get('ul_fs_indices') or ([ul_fs_idx] if ul_fs_idx > 0 else [])):
                    if 0 < idx_val <= len(ul_feature_sets):
                        fs = ul_feature_sets[idx_val - 1]
                        band_details[label]['has_ul_fs'] = True
                        band_details[label]['ul_mimo'] = max(band_details[label]['ul_mimo'], fs['mimo'])
                        band_details[label]['ul_qam'] = max(band_details[label]['ul_qam'], fs['qam'])
                        band_details[label]['ul_bw'] = max(band_details[label]['ul_bw'], fs['bw'])

    lte_ca = []
    nr_ca = []
    en_dc = []
    has_dual_low_band_ca = False

    for combo_info, band_params in combos:
        for bp_configs, bcs_mask in band_params:
            bands = []
            for bc in bp_configs:
                raw_band = bc['band']
                bands.append(get_band_label(raw_band))
            bands = sorted(list(set(bands)), key=lambda x: (x[1], x[2]))
            if not bands:
                continue

            band_labels = [x[0] for x in bands]
            if sum(1 for lbl in band_labels if lbl in _LOW_BANDS) >= 2:
                has_dual_low_band_ca = True

            has_nr = any(x[1] for x in bands)
            has_lte = any(not x[1] for x in bands)
            combo_str = " + ".join(band_labels)

            if has_nr and has_lte:
                en_dc.append(combo_str)
            elif has_nr:
                nr_ca.append(combo_str)
            else:
                lte_ca.append(combo_str)

    lte_ca = sorted(list(set(lte_ca)))
    nr_ca = sorted(list(set(nr_ca)))
    en_dc = sorted(list(set(en_dc)))

    mimo_dl_str = f"{max_dl_mimo}x{max_dl_mimo}" if max_dl_mimo in (1, 2, 4, 8) else f"{max_dl_mimo} layers"
    mimo_ul_str = "Yes (2x2)" if max_ul_mimo > 1 else "No"
    qam_dl_str = "QAM256" if max_dl_qam == 2 else "QAM64"
    qam_ul_str = "QAM256" if max_ul_qam == 2 else "QAM64"

    sorted_labels = sort_band_labels(unique_bands)

    filename = os.path.basename(out_path)
    filename_no_ext = filename.replace('.md', '').replace('.toml', '').replace('.txt', '')

    # Detect legacy (Exynos 5300) vs hashed (Exynos 5400) format from the filename.
    parts = filename_no_ext.rsplit('_', 1)
    if len(parts) == 2 and parts[1].isdigit():
        carrier = parts[0]
        is_legacy_format = False
    else:
        carrier = filename_no_ext
        is_legacy_format = True

    has_band_40 = ("B40" in unique_bands) or ("n40" in unique_bands)
    has_mmwave = bool(unique_bands & {"n257", "n258", "n260", "n261"})

    model, tier = classify_uecap_profile(
        is_legacy_format=is_legacy_format,
        max_dl_mimo=max_dl_mimo,
        has_dual_low_band_ca=has_dual_low_band_ca,
        has_band_40=has_band_40,
        has_mmwave=has_mmwave,
        carrier=carrier,
    )

    with open(out_path, 'w', encoding='utf-8') as f:
        f.write(f"# UE Capability Summary: {filename.replace('.md', '')}\n\n")
        f.write(f"- **Carrier ID**: {carrier_id if carrier_id is not None else 0}\n")
        f.write(f"- **Modem Config Version**: {version if version is not None else 0}\n")
        f.write(f"- **Likely Device Model**: {model}\n")
        f.write(f"- **Hardware Tier**: {tier}\n")
        f.write(f"- **Supported Bands**: {', '.join(sorted_labels)}\n")
        f.write(f"- **Max DL MIMO**: {mimo_dl_str}\n")
        f.write(f"- **Max UL MIMO**: {mimo_ul_str}\n")
        f.write(f"- **Max Modulation**: {qam_dl_str} DL / {qam_ul_str} UL\n")
        f.write(f"- **Dual Low-Band CA**: {'Yes' if has_dual_low_band_ca else 'No'}\n")
        f.write(
            f"- **Total Combinations**: {len(combos)} ({len(lte_ca)} LTE-CA, "
            f"{len(nr_ca)} NR-CA, {len(en_dc)} EN-DC)\n\n"
        )

        f.write("## Band Capabilities\n\n")
        f.write("| Band | Max DL MIMO | Max DL BW | Max DL QAM | Max UL MIMO | Max UL BW | Max UL QAM |\n")
        f.write("|------|-------------|-----------|------------|-------------|-----------|------------|\n")
        for label in sorted_labels:
            d = band_details[label]
            is_sdl = d['num'] in (32, 75) or (d['is_nr'] is False and d['max_ul_bw_class'] == 0 and not d['has_ul_fs'])
            if d['has_dl_fs']:
                m_dl = f"{d['dl_mimo']}x{d['dl_mimo']}" if d['dl_mimo'] in (1, 2, 4, 8) else f"{d['dl_mimo']} layers"
                dl_bw_val = f"{d['dl_bw']} MHz" if d['dl_bw'] > 0 else "N/A"
                q_dl = "QAM256" if d['dl_qam'] == 2 else "QAM64"
            else:
                m_dl = "E-UTRA" if not d['is_nr'] else "N/A"
                dl_bw_val = f"Class {d['max_dl_bw_class']}" if d['max_dl_bw_class'] > 0 else "N/A"
                q_dl = "E-UTRA" if not d['is_nr'] else "N/A"

            if is_sdl:
                m_ul = "N/A (SDL)"
                ul_bw_val = "N/A"
                q_ul = "N/A"
            elif d['has_ul_fs']:
                m_ul = "2x2" if d['ul_mimo'] > 1 else "1x1"
                ul_bw_val = f"{d['ul_bw']} MHz" if d['ul_bw'] > 0 else "N/A"
                q_ul = "QAM256" if d['ul_qam'] == 2 else "QAM64"
            else:
                m_ul = "E-UTRA" if not d['is_nr'] else "N/A"
                ul_bw_val = f"Class {d['max_ul_bw_class']}" if d['max_ul_bw_class'] > 0 else "N/A"
                q_ul = "E-UTRA" if not d['is_nr'] else "N/A"

            f.write(f"| {label} | {m_dl} | {dl_bw_val} | {q_dl} | {m_ul} | {ul_bw_val} | {q_ul} |\n")
        f.write("\n")

        f.write(f"## Band Combinations ({len(combos)})\n\n")
        if lte_ca:
            f.write(f"### LTE-CA Combinations ({len(lte_ca)})\n")
            for c in lte_ca:
                f.write(f"- {c}\n")
            f.write("\n")
        if nr_ca:
            f.write(f"### NR-CA Combinations ({len(nr_ca)})\n")
            for c in nr_ca:
                f.write(f"- {c}\n")
            f.write("\n")
        if en_dc:
            f.write(f"### EN-DC Combinations ({len(en_dc)})\n")
            for c in en_dc:
                f.write(f"- {c}\n")
            f.write("\n")

def bcd_to_plmn(val):
    """Convert a 3GPP TS 24.008 3-byte BCD-encoded PLMN integer to ``MCC-MNC``.

    In ``ap_plmn_mapping.binarypb``, the three TBCD octets are packed big-endian:
      - byte 2 (bits 16..23): MCC digit 2 (high nibble), MCC digit 1 (low nibble)
      - byte 1 (bits 8..15):  MNC digit 3 (high nibble, 0xF if 2-digit), MCC digit 3 (low nibble)
      - byte 0 (bits 0..7):   MNC digit 2 (high nibble), MNC digit 1 (low nibble)
    """
    byte0 = val & 0xFF
    byte1 = (val >> 8) & 0xFF
    byte2 = (val >> 16) & 0xFF

    mcc1 = byte2 & 0x0F
    mcc2 = (byte2 >> 4) & 0x0F
    mcc3 = byte1 & 0x0F
    mnc3 = (byte1 >> 4) & 0x0F
    mnc1 = byte0 & 0x0F
    mnc2 = (byte0 >> 4) & 0x0F

    mcc = f"{mcc1}{mcc2}{mcc3}"
    mnc = f"{mnc1}{mnc2}" + (str(mnc3) if mnc3 != 0x0F else "")
    return f"{mcc}-{mnc}"

def decode_ap_plmn_mapping_toml(data, out_path):
    """Decode AP-to-PLMN mapping data to a TOML file."""
    fields = parse_protobuf_uecap(data)
    with open(out_path, 'w') as f:
        f.write("# Compiled automatically from ap_plmn_mapping.binarypb\n\n")
        for fnum, ftype, val in fields:
            if fnum == 1 and ftype == 'length_delimited':
                mapping_fields = parse_protobuf_uecap(val)
                plmns = []
                profile = ""
                profile_id = 0
                for efnum, eftype, eval in mapping_fields:
                    if efnum == 1 and eftype == 'varint':
                        plmns.append(bcd_to_plmn(eval))
                    elif efnum == 2 and eftype == 'varint':
                        profile_id = eval
                    elif efnum == 3 and eftype == 'length_delimited':
                        profile = eval.decode('utf-8', errors='ignore')
                if profile or plmns:
                    plmn_list_str = ", ".join(f'"{x}"' for x in plmns)
                    f.write("[[mapping]]\n")
                    f.write(f'profile = "{profile}"\n')
                    f.write(f"profile_id = {profile_id}\n")
                    f.write(f"plmns = [ {plmn_list_str} ]\n\n")

def decode_ap_plmn_mapping_txt(data, out_path):
    """Decode AP-to-PLMN mapping data to a text file."""
    fields = parse_protobuf_uecap(data)
    with open(out_path, 'w') as f:
        f.write("=== AP TO PLMN PROFILE MAPPINGS ===\n\n")
        for fnum, ftype, val in fields:
            if fnum == 1 and ftype == 'length_delimited':
                mapping_fields = parse_protobuf_uecap(val)
                plmns = []
                profile = ""
                profile_id = 0
                for efnum, eftype, eval in mapping_fields:
                    if efnum == 1 and eftype == 'varint':
                        plmns.append(bcd_to_plmn(eval))
                    elif efnum == 2 and eftype == 'varint':
                        profile_id = eval
                    elif efnum == 3 and eftype == 'length_delimited':
                        profile = eval.decode('utf-8', errors='ignore')
                if profile or plmns:
                    f.write(
                        f"Profile: {profile:<15} (ID: {profile_id:<3}) -> "
                        f"PLMNs: {', '.join(plmns)}\n"
                    )

def _is_target_uecap(entry_name: str, countries: list[str]) -> bool:
    """Returns True if a ``uecapconfig`` filename matches the requested country filter."""
    if entry_name == 'ap_plmn_mapping.binarypb':
        return True
    if 'all' in countries:
        return True
    name_clean = entry_name.lower().replace('.binarypb', '')
    tokens = name_clean.split('_')
    for country in countries:
        suffixes = COUNTRY_TO_SUFFIX.get(country.lower(), [f"_{country.lower()}"])
        for suffix in suffixes:
            s_lower = suffix.lower().lstrip('_')
            if s_lower in tokens:
                return True
    return False


def _extract_uecaps_from_fs(
    fs: PartitionFS,
    info: dict,
    countries: list[str],
    out_format: str,
    export_bin: bool,
    out_base_dir: str,
    *,
    modem_bundle_bytes: bytes | None = None,
) -> None:
    """Extracts Shannon uecapconfig OR decoded MediaTek mdota/DRDI capabilities from vendor FS."""
    uecap_path = None
    for candidate in ('/firmware/uecapconfig', '/uecapconfig'):
        if fs.exists(candidate):
            uecap_path = candidate
            break

    if uecap_path:
        target_dir = os.path.join(out_base_dir, info['dir_name'], 'uecaps')
        bin_dir = os.path.join(target_dir, 'bin')
        pb_dir = os.path.join(target_dir, 'binarypb')
        md_dir = os.path.join(target_dir, 'markdown')

        os.makedirs(target_dir, exist_ok=True)
        if export_bin:
            os.makedirs(bin_dir, exist_ok=True)
            os.makedirs(pb_dir, exist_ok=True)
        if out_format != 'none':
            os.makedirs(md_dir, exist_ok=True)

        extracted_count = 0
        for entry_name in fs.listdir(uecap_path):
            if not _is_target_uecap(entry_name, countries):
                continue
            try:
                data = fs.read_file(f"{uecap_path}/{entry_name}")
                if export_bin:
                    with open(os.path.join(pb_dir, entry_name), 'wb') as out_pb:
                        out_pb.write(data)
                    with open(os.path.join(bin_dir, entry_name.replace('.binarypb', '.bin')), 'wb') as out_bin:
                        out_bin.write(data)

                if out_format != 'none':
                    ext = '.toml' if out_format == 'toml' else ('.md' if out_format == 'markdown' else '.txt')
                    out_path = os.path.join(md_dir, entry_name.replace('.binarypb', ext))
                    if entry_name == 'ap_plmn_mapping.binarypb':
                        if out_format in ('toml', 'markdown'):
                            decode_ap_plmn_mapping_toml(data, out_path)
                        else:
                            decode_ap_plmn_mapping_txt(data, out_path)
                    else:
                        try:
                            if out_format == 'toml':
                                decode_uecap_to_toml(data, out_path)
                            elif out_format == 'markdown':
                                decode_uecap_to_markdown(data, out_path, device_model=info['device'])
                            else:
                                decode_uecap_to_text(data, out_path)
                        except Exception as dec_err:
                            with open(out_path, 'w', encoding='utf-8') as err_f:
                                err_f.write(f"# Failed to parse uecap: {dec_err}\n")
                extracted_count += 1
            except Exception as child_err:
                print(f"  Failed to process {entry_name}: {child_err}")

        print(f"Successfully extracted {extracted_count} Shannon UE capability config(s) to {target_dir}")
        return

    # MediaTek modem (Pixel 11+): emit verified mdota_manifest.toml (+ statically decoded DRDI combos).
    for candidate in ('/etc/mdota/custom', '/mdota/custom'):
        if fs.exists(candidate):
            _extract_modem_config_from_fs(fs, info, out_base_dir, modem_bundle_bytes=modem_bundle_bytes)
            if not modem_bundle_bytes:
                print(
                    f"Note: {info['device']} uses MediaTek MCF ({MODEM_MEDIATEK_M90}); "
                    "modem-bundle.img.gz was not supplied, so only MCF metadata/hashes were saved."
                )
            return

    print(f"Warning: {info['device']}: No UE capability or mdota configs found.")


def redecode_uecaps_dir(build_dir: str, out_format: str = 'markdown') -> int:
    """Re-decodes all local ``uecaps/binarypb/*.binarypb`` files inside an extracted build directory."""
    pb_dir = os.path.join(build_dir, 'uecaps', 'binarypb')
    md_dir = os.path.join(build_dir, 'uecaps', 'markdown')
    if not os.path.isdir(pb_dir):
        return 0
    os.makedirs(md_dir, exist_ok=True)
    ext = '.toml' if out_format == 'toml' else ('.md' if out_format == 'markdown' else '.txt')
    count = 0
    for pb_file in sorted(glob.glob(os.path.join(pb_dir, '*.binarypb'))):
        entry_name = os.path.basename(pb_file)
        with open(pb_file, 'rb') as f:
            data = f.read()
        out_path = os.path.join(md_dir, entry_name.replace('.binarypb', ext))
        if entry_name == 'ap_plmn_mapping.binarypb':
            if out_format in ('toml', 'markdown'):
                decode_ap_plmn_mapping_toml(data, out_path)
            else:
                decode_ap_plmn_mapping_txt(data, out_path)
        else:
            if out_format == 'toml':
                decode_uecap_to_toml(data, out_path)
            elif out_format == 'markdown':
                decode_uecap_to_markdown(data, out_path)
            else:
                decode_uecap_to_text(data, out_path)
        count += 1
    print(f"Re-decoded {count} UE capability file(s) in {md_dir}")
    return count


def extract_uecaps(
    fz,
    countries,
    out_format,
    export_bin,
    out_base_dir,
    *,
    image_info=None,
    archive=None,
):
    """Extract UE capability data (Shannon) or verified MCF manifest (MediaTek) from an image or OTA."""
    info = image_info or parse_image_name(fz)
    if not info:
        return

    print(f"\n================ Processing {info['device']} (Codename: {info['codename']}) ================")

    # Keep Exynos 5300 vs 5400 cleanly identified in logs.
    modem_fam = get_modem_family(info['codename'])
    if modem_fam in (MODEM_EXYNOS_5300, MODEM_EXYNOS_5400, MODEM_MEDIATEK_M90):
        print(f"Modem family: {modem_fam}")

    if archive is not None or is_ota_source(fz):
        ota = archive or open_source_archive(fz)
        stream = ota.open_partition_stream('vendor')
        fs = open_partition_fs(stream)
        try:
            modem_bundle = _load_modem_bundle_from_ota(ota) if modem_fam == MODEM_MEDIATEK_M90 else None
            _extract_uecaps_from_fs(
                fs,
                info,
                countries,
                out_format,
                export_bin,
                out_base_dir,
                modem_bundle_bytes=modem_bundle,
            )
            bytes_mb = ota.source.bytes_downloaded / 1e6
            print(f"  OTA stream type={fs.fs_type}, cumulative download={bytes_mb:.2f} MB")
        finally:
            fs.close()
        return

    if not os.path.exists(fz):
        print(f"Error: Factory zip file '{fz}' does not exist.")
        return

    temp_img_path = f"temp_vendor_uecap_{info['codename']}.img"
    temp_dir = f"temp_vendor_uecap_extracted_{info['codename']}"

    try:
        if not extract_partition_to_directory(fz, info['codename'], 'vendor.img', temp_img_path, temp_dir):
            print(f"Failed to extract vendor.img from {fz}")
            return

        from .ota import LocalDirFS

        local_fs = LocalDirFS(temp_dir)
        modem_bundle = _load_modem_bundle_from_factory_zip(fz) if modem_fam == MODEM_MEDIATEK_M90 else None
        _extract_uecaps_from_fs(
            local_fs,
            info,
            countries,
            out_format,
            export_bin,
            out_base_dir,
            modem_bundle_bytes=modem_bundle,
        )

    finally:
        if os.path.exists(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        if os.path.exists(temp_img_path):
            os.remove(temp_img_path)
