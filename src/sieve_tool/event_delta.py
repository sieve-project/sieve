import copy
import os
from typing import Any

from sieve_tool.constants import SIEVE_IDX_SKIP, SIEVE_VALUE_MASK, match_mask_regex


def diff_event_as_list(
    prev_event: list[Any], cur_event: list[Any]
) -> tuple[list[Any] | None, list[Any] | None]:
    prev_len = len(prev_event)
    cur_len = len(cur_event)
    min_len = min(prev_len, cur_len)
    diff_prev_event: list[Any] = [SIEVE_IDX_SKIP] * prev_len
    diff_cur_event: list[Any] = [SIEVE_IDX_SKIP] * cur_len
    for i in range(min_len):
        if isinstance(cur_event[i], dict):
            if not isinstance(prev_event[i], dict):
                diff_prev_event[i] = prev_event[i]
                diff_cur_event[i] = cur_event[i]
            else:
                sub_diff_prev_event, sub_diff_cur_event = diff_event_as_map(
                    prev_event[i], cur_event[i]
                )
                if sub_diff_prev_event is None or sub_diff_cur_event is None:
                    continue
                diff_prev_event[i] = sub_diff_prev_event
                diff_cur_event[i] = sub_diff_cur_event
        elif isinstance(cur_event[i], list):
            if not isinstance(prev_event[i], list):
                diff_prev_event[i] = prev_event[i]
                diff_cur_event[i] = cur_event[i]
            else:
                sub_prev_list, sub_cur_list = diff_event_as_list(
                    prev_event[i], cur_event[i]
                )
                if sub_prev_list is None or sub_cur_list is None:
                    continue
                diff_prev_event[i] = sub_prev_list
                diff_cur_event[i] = sub_cur_list
        else:
            if prev_event[i] != cur_event[i]:
                diff_prev_event[i] = prev_event[i]
                diff_cur_event[i] = cur_event[i]
    if prev_len > min_len:
        for i in range(min_len, prev_len):
            diff_prev_event[i] = prev_event[i]
    if cur_len > min_len:
        for i in range(min_len, cur_len):
            diff_cur_event[i] = cur_event[i]
    if cur_len == prev_len:
        keep = False
        for i in range(cur_len):
            if (
                diff_prev_event[i] != SIEVE_IDX_SKIP
                or diff_cur_event[i] != SIEVE_IDX_SKIP
            ):
                keep = True
        if not keep:
            return None, None
    return diff_prev_event, diff_cur_event


def diff_event_as_map(
    prev_event: dict[str, Any], cur_event: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    diff_prev_event: dict[str, Any] = {}
    diff_cur_event: dict[str, Any] = {}

    common_keys = set(cur_event.keys()).intersection(prev_event.keys())
    pdc_keys = set(prev_event.keys()).difference(cur_event.keys())
    cdp_keys = set(cur_event.keys()).difference(prev_event.keys())
    for key in common_keys:
        if isinstance(cur_event[key], dict):
            if not isinstance(prev_event[key], dict):
                diff_prev_event[key] = prev_event[key]
                diff_cur_event[key] = cur_event[key]
            else:
                sub_diff_prev_event, sub_diff_cur_event = diff_event_as_map(
                    prev_event[key], cur_event[key]
                )
                if sub_diff_prev_event is None or sub_diff_cur_event is None:
                    continue
                diff_prev_event[key] = sub_diff_prev_event
                diff_cur_event[key] = sub_diff_cur_event
        elif isinstance(cur_event[key], list):
            if not isinstance(prev_event[key], list):
                diff_prev_event[key] = prev_event[key]
                diff_cur_event[key] = cur_event[key]
            else:
                sub_prev_list, sub_cur_list = diff_event_as_list(
                    prev_event[key], cur_event[key]
                )
                if sub_prev_list is None or sub_cur_list is None:
                    continue
                diff_prev_event[key] = sub_prev_list
                diff_cur_event[key] = sub_cur_list
        else:
            if prev_event[key] != cur_event[key]:
                diff_prev_event[key] = prev_event[key]
                diff_cur_event[key] = cur_event[key]
    for key in pdc_keys:
        diff_prev_event[key] = prev_event[key]
    for key in cdp_keys:
        diff_cur_event[key] = cur_event[key]
    if len(diff_cur_event) == 0 and len(diff_prev_event) == 0:
        return None, None
    return diff_prev_event, diff_cur_event


def canonicalize_value(value: str) -> str:
    if match_mask_regex(value):
        return SIEVE_VALUE_MASK
    else:
        return value


def canonicalize_event_as_list(
    event: list[Any], parent_path: str, masked_keys: set[str], masked_paths: set[str]
) -> None:
    for i in range(len(event)):
        current_path = os.path.join(parent_path, "*")
        if current_path in masked_paths:
            event[i] = SIEVE_VALUE_MASK
            continue
        if isinstance(event[i], list):
            canonicalize_event_as_list(
                event[i], current_path, masked_keys, masked_paths
            )
        elif isinstance(event[i], dict):
            canonicalize_event_as_map(event[i], current_path, masked_keys, masked_paths)
        elif isinstance(event[i], str):
            event[i] = canonicalize_value(event[i])


def canonicalize_event_as_map(
    event: dict[str, Any],
    parent_path: str,
    masked_keys: set[str],
    masked_paths: set[str],
) -> None:
    for key in event:
        current_path = os.path.join(parent_path, key)
        if key in masked_keys or current_path in masked_paths:
            event[key] = SIEVE_VALUE_MASK
            continue
        if isinstance(event[key], dict):
            canonicalize_event_as_map(
                event[key], current_path, masked_keys, masked_paths
            )
        elif isinstance(event[key], list):
            canonicalize_event_as_list(
                event[key], current_path, masked_keys, masked_paths
            )
        elif isinstance(event[key], str):
            event[key] = canonicalize_value(event[key])


def canonicalize_event(
    event: dict[str, Any], masked_keys: set[str], masked_paths: set[str]
) -> None:
    canonicalize_event_as_map(event, "", masked_keys, masked_paths)


def diff_event(
    prev_event: dict[str, Any],
    cur_event: dict[str, Any],
    masked_keys: set[str],
    masked_paths: set[str],
    trim_ka: bool = False,
    can: bool = True,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    prev_event_copy = copy.deepcopy(prev_event)
    cur_event_copy = copy.deepcopy(cur_event)
    if trim_ka:
        trim_kind_apiversion(prev_event_copy)
        trim_kind_apiversion(cur_event_copy)
    if can:
        canonicalize_event(prev_event_copy, masked_keys, masked_paths)
        canonicalize_event(cur_event_copy, masked_keys, masked_paths)
    diff_prev_event, diff_cur_event = diff_event_as_map(prev_event_copy, cur_event_copy)
    return diff_prev_event, diff_cur_event


def part_of_event_as_list(small_event: list[Any], large_event: list[Any]) -> bool:
    if len(small_event) != len(large_event):
        return False
    for i in range(len(small_event)):
        small_val = small_event[i]
        large_val = large_event[i]
        if small_val == SIEVE_IDX_SKIP:
            continue
        if isinstance(small_val, dict):
            if isinstance(large_val, dict):
                if not part_of_event_as_map(small_val, large_val):
                    return False
            else:
                return False
        elif isinstance(small_val, list):
            if isinstance(large_val, list):
                if not part_of_event_as_list(small_val, large_val):
                    return False
            else:
                return False
        else:
            if small_val != large_val:
                return False
    return True


def part_of_event_as_map(
    small_event: dict[str, Any], large_event: dict[str, Any]
) -> bool:
    for key in small_event:
        if key not in large_event:
            return False
    for key in small_event:
        small_val = small_event[key]
        large_val = large_event[key]
        if isinstance(small_val, dict):
            if isinstance(large_val, dict):
                if not part_of_event_as_map(small_val, large_val):
                    return False
            else:
                return False
        elif isinstance(small_val, list):
            if isinstance(large_val, list):
                if not part_of_event_as_list(small_val, large_val):
                    return False
            else:
                return False
        else:
            if small_val != large_val:
                return False
    return True


def conflicting_event_payload(
    small_event: dict[str, Any] | None,
    large_event: dict[str, Any],
    masked_keys: set[str],
    masked_paths: set[str],
) -> bool:
    if small_event is None:
        return False
    large_event_copy = copy.deepcopy(large_event)
    canonicalize_event(large_event_copy, masked_keys, masked_paths)
    return not part_of_event_as_map(small_event, large_event_copy)


def same_key(prev_event: dict[str, Any], cur_event: dict[str, Any]) -> bool:
    diff_keys = set(prev_event.keys()).symmetric_difference(set(cur_event.keys()))
    if len(diff_keys) != 0:
        return False
    common_keys = set(prev_event.keys()).intersection(set(cur_event.keys()))
    for key in common_keys:
        if isinstance(prev_event[key], dict):
            if not isinstance(cur_event[key], dict):
                return False
            if not same_key(prev_event[key], cur_event[key]):
                return False
    return True


def trim_kind_apiversion(event: dict[str, Any]) -> None:
    event.pop("kind", None)
    event.pop("apiVersion", None)
