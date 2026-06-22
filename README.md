# OCI Volume Inventory

Inventory OCI block volumes and boot volumes in a single region, across a tenancy
or a selected compartment subtree, and write the results to a CSV file.

The script reports:

- Block volumes and boot volumes
- Compartment path and compartment OCID
- Volume creation time
- Best-effort creator name from `Oracle-Tags` or OCI Audit
- Whether the volume has an active compute attachment
- Attached compute instance OCIDs, when applicable

## Requirements

- Python 3
- OCI Python SDK
- OCI CLI-style config file, usually `~/.oci/config`, or an OCI compute
  instance configured for instance principal authentication

Install the SDK:

```bash
pip install oci
```

## Authentication

The script supports two authentication methods:

- `api_key`: Uses an OCI config file and profile. This is the default.
- `instance_principal`: Uses the instance principal of the OCI compute instance
  where the script is running.

## OCI Permissions

The OCI user or instance principal running the script needs permissions to read:

- Compartments
- Block volumes
- Boot volumes
- Compute volume attachments
- Compute boot volume attachments
- Audit events

Example policy shape:

```text
Allow group <group-name> to inspect compartments in tenancy
Allow group <group-name> to inspect volumes in tenancy
Allow group <group-name> to inspect boot-volumes in tenancy
Allow group <group-name> to inspect volume-attachments in tenancy
Allow group <group-name> to read audit-events in tenancy
```

For instance principal authentication, use a dynamic group:

```text
Allow dynamic-group <dynamic-group-name> to inspect compartments in tenancy
Allow dynamic-group <dynamic-group-name> to inspect volumes in tenancy
Allow dynamic-group <dynamic-group-name> to inspect boot-volumes in tenancy
Allow dynamic-group <dynamic-group-name> to inspect volume-attachments in tenancy
Allow dynamic-group <dynamic-group-name> to read audit-events in tenancy
```

Adjust the scope from `tenancy` to a compartment if you only want to allow
inventory within a specific compartment tree.

## Usage

Scan all accessible compartments in the tenancy for one region:

```bash
python3 oci_volume_inventory.py --region us-ashburn-1
```

By default, the output file is:

```text
oci_volume_inventory_<region>.csv
```

For example:

```text
oci_volume_inventory_us-ashburn-1.csv
```

Specify an output file:

```bash
python3 oci_volume_inventory.py \
  --region us-ashburn-1 \
  --output volumes.csv
```

Scan one compartment and all accessible active subcompartments:

```bash
python3 oci_volume_inventory.py \
  --region us-ashburn-1 \
  --compartment-id ocid1.compartment.oc1..example \
  --output volumes.csv
```

Use a non-default OCI config profile:

```bash
python3 oci_volume_inventory.py \
  --region us-ashburn-1 \
  --profile MYPROFILE
```

Use a non-default OCI config file:

```bash
python3 oci_volume_inventory.py \
  --region us-ashburn-1 \
  --config-file /path/to/config
```

Use instance principal authentication from an OCI compute instance:

```bash
python3 oci_volume_inventory.py \
  --region us-ashburn-1 \
  --auth instance_principal \
  --output volumes.csv
```

## Output Columns

The CSV contains these columns:

| Column | Description |
| --- | --- |
| `region` | OCI region queried by the script. |
| `volume_type` | `block` or `boot`. |
| `volume_name` | Volume display name. |
| `volume_ocid` | Volume OCID. |
| `compartment_path` | Compartment path using `:` as the separator. |
| `compartment_ocid` | Compartment OCID. |
| `availability_domain` | Availability domain where the volume exists. |
| `lifecycle_state` | Volume lifecycle state. |
| `size_gbs` | Volume size in GB. |
| `time_created` | Volume creation timestamp from the volume object. |
| `created_by` | Best-effort creator name from `Oracle-Tags` or OCI Audit. |
| `attachment_status` | `ATTACHED` if an active attachment exists, otherwise `DETACHED`. |
| `attachment_states` | Raw attachment lifecycle states returned by OCI. |
| `compute_instance_ocids` | Attached compute instance OCIDs, separated by semicolons. |
