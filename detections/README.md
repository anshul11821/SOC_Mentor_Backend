# soc-detections

Sigma rules and test data for the Detection corners of the SOC Operator programme, Volume 0 (Bridge) and Volume 1 (Triage). Local first version of `github.com/secureitlab/soc-operator-detections`.

## Layout

```
rules/sigma/<tactic>/<name>.yml        one Sigma rule per file, chapter named in a comment
tests/true_positive/<name>.jsonl       >= 3 synthetic events the rule must fire on
tests/benign/<name>.jsonl              >= 3 look-alike events it must not fire on
check.py                               runs every rule against both datasets
```

Test data is synthetic: `.example` domains, documentation IP ranges, invented hosts and users.

## Run

```
python check.py
```

Python 3.13 and PyYAML only. Exits non-zero if a true-positive event is missed, a benign event fires, a rule lacks a required field, or a runnable rule has no datasets. `check.py` is a small evaluator, not sigma-cli: single-event matching with equality, lists, `contains` / `startswith` / `endswith` / `re` / `all` / `lt` / `gt`, and `and` / `or` / `not` / parentheses / `1 of selection_*` / `all of selection_*`. Aggregation, timeframe and correlation are out of scope; those rules are skipped with a printed note.

## Rules

41 rules: 1 printed in a chapter (copied as printed), 40 written for the repo (`status: experimental`; the chapters name them in a Detection corner but do not print them). "Tested" means check.py runs it against datasets; `no` means it needs aggregation, correlation or a baseline, has no datasets, and is not run by check.py.

| Rule | Chapter | ATT&CK | Tested |
|---|---|---|---|
| `execution/office_spawns_encoded_powershell` (printed) | V1-C02 | T1059.001, T1566.001 | yes |
| `persistence/new_service_unsigned_binary` | V0-C03 | T1543.003 | yes |
| `defense_evasion/security_log_cleared_1102` | V0-C03 | T1070.001 | yes |
| `linux/authorized_keys_modified` | V0-C04 | T1098.004 | yes |
| `linux/cron_curl_pipe_bash` | V0-C04 | T1053.003, T1059.004 | yes |
| `linux/execution_from_tmp_devshm` | V0-C04 | T1036.005, T1059.004 | yes |
| `network/beacon_low_jitter_interval` | V0-C05 | T1071.001, T1571 | no |
| `network/dns_high_entropy_subdomains` | V0-C05 | T1048.003, T1071.004 | yes |
| `identity/legacy_auth_attempt` | V0-C06 | T1078, T1110.003 | yes |
| `identity/signin_unfamiliar_device_privileged_app` | V0-C06 | T1078.004 | yes |
| `initial_access/inbound_cousin_domain_newly_registered` | V1-C06 | T1566.002 | yes |
| `identity/inbox_rule_external_forward` | V1-C06 | T1114.003 | yes |
| `initial_access/mail_auth_dmarc_fail_display_match` | V1-C06 | T1566, T1684.001 | yes |
| `identity/signin_new_device_after_mail_click` | V1-C06 | T1078, T1566.002 | no |
| `execution/interpreter_from_repo_path` | V1-C07 | T1059.006, T1059.007 | yes |
| `execution/rundll32_unsigned_dll_programdata` | V1-C07 | T1218.011, T1574.002 | yes |
| `identity/legacy_auth_success_after_failures` | V1-C08 | T1078, T1110.003 | no |
| `identity/mfa_fatigue_multiple_denies_then_approve` | V1-C08 | T1621 | no |
| `credential_access/spray_low_and_slow_many_accounts` | V1-C08 | T1110.003 | no |
| `credential_access/stuffing_single_attempt_wide` | V1-C08 | T1110.004 | no |
| `persistence/web_tier_first_egress_destination` | V1-C09 | T1071.001 | no |
| `persistence/webroot_scriptfile_created_then_requested` | V1-C09 | T1505.003 | no |
| `persistence/webserver_spawns_shell` | V1-C09 | T1190, T1505.003 | yes |
| `exfiltration/bulk_fileaccess_offbaseline_selection_spread` | V1-C10 | T1039 | no |
| `exfiltration/dlp_personal_cloud_upload` | V1-C10 | T1567.002 | yes |
| `exfiltration/usb_first_seen_mass_copy` | V1-C10 | T1052.001 | no |
| `cloud/assumerole_first_seen_principal_pair` | V1-C11 | T1078.004 | no |
| `cloud/inbox_rule_external_forward_or_keyword_delete` | V1-C11 | T1114.003, T1564.008 | yes |
| `cloud/oauth_consent_unverified_publisher_mail_scopes` | V1-C11 | T1528 | yes |
| `cloud/s3_policy_public_then_object_read` | V1-C11 | T1530 | no |
| `cloud/token_replay_device_mismatch` | V1-C11 | T1550.001 | yes |
| `identity/helpdesk_reset_sensitive_account_no_callback` | V1-C06A | T1684.001, T1078.004 | yes |
| `identity/mfa_method_added_unmanaged_device` | V1-C06A | T1098.005 | yes |
| `identity/signin_new_device_after_helpdesk_reset` | V1-C06A | T1078.004, T1684.001 | no |
| `cloud/inbox_rule_hides_finance_mail` | V1-C06A | T1564.008 | yes |
| `execution/document_text_addresses_ai_assistant` | V1-C11A | T1698 | yes |
| `execution/assistant_web_request_first_seen_domain` | V1-C11A | T1698, T1700 | yes |
| `cloud/oauth_consent_ai_app_mailbox_access` | V1-C11A | T1528 | yes |
| `cloud/ai_app_mailbox_reads_hosting_network` | V1-C11A | T1114.002, T1550.001 | yes |
| `exfiltration/dlp_upload_public_ai_chatbot` | V1-C11A | T1567 | yes |
| `collection/log_source_silent_beyond_sla` | V1-C12 | T1562.006 | no |

## Not here yet

- SPL / KQL / ES|QL / Wazuh conversions (the chapters promise them; none generated).
- Volumes 2 to 4.
- Real CI (check.py is not wired to any pipeline), tenant overlays (`rules/overlays/`), CONTRIBUTING.md.
- `evidence_tooling_allowlist` (V1-C05): named in a chapter but it is an allowlist, not a detection, so no rule was written.
- Datasets for the 14 rules marked `no`; their conditions are placeholders until a SIEM with aggregation or correlation is available.
