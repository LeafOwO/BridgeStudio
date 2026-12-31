"""Project only display fields from the validated header. Never use a remote label as a path."""
from __future__ import annotations

import re

from agentbridge.services import lora
from . import sites


# Match the specific variants before their family. The second field is a safe
# default top-level directory for a library that doesn't already have one.
_FAMILIES = (
    ('Krea 2 CN', 'Krea2CN', ('krea2cn', 'krea2controlnet')),
    ('Krea 2', 'Krea2', ('krea2', 'kreatwo')),
    ('MOSS Image', 'MOSS Image', ('mossimage', 'mossimg')),
    ('Qwen Image', 'Qwen Image', ('qwenimage', 'qwenimg')),
    ('Z-Image', 'Z-Image', ('zimage',)),
    ('Illustrious', 'Illustrious', ('illustrious',)),
    ('Pony', 'Pony', ('pony',)),
    ('SDXL', 'SDXL', ('sdxl', 'stablediffusionxl')),
    ('SD 1.5', 'SD1.5', ('sd15', 'sdv15', 'stablediffusionv1', 'stablediffusion15')),
    ('SD 2.1', 'SD2.1', ('sd21', 'sdv21')),
    ('SD 2.0', 'SD2.0', ('sd20', 'sdv2')),
    ('SD 3.5', 'SD3.5', ('sd35', 'stablediffusion35')),
    ('Flux.2', 'Flux2', ('flux2',)),
    ('Flux.1', 'Flux', ('flux1', 'fluxdev', 'fluxschnell', 'fluxkrea')),
    ('Hunyuan Video', 'Hunyuan Video', ('hunyuanvideo',)),
    ('Wan 2.2', 'Wan2.2', ('wan22',)),
    ('Wan 2.1', 'Wan2.1', ('wan21',)),
)


def _key(value):
    return re.sub('[^a-z0-9]', '', value.casefold())


def _family(value):
    key = _key(value)
    for label, folder, aliases in _FAMILIES:
        if key == _key(folder) or any(alias in key for alias in aliases):
            return label, folder, aliases
    return None


def folder_for(base, folders):
    if not base:
        return ''
    names = {_key(name): name for name in folders}
    family = _family(base)
    if not family:
        return names.get(_key(base), '') if _key(base) else ''
    _, default, aliases = family
    for key in (_key(base), _key(default), *aliases):
        if key in names:
            return names[key]
    return default


def header_fields(meta, filename):
    result = {}
    for key in ('modelspec.base_model', 'base_model', 'ss_base_model_version', 'modelspec.architecture', 'ss_sd_model_name'):
        value = sites._text(meta.get(key), 120)
        if not value or value.lower() in ('unknown', 'other', 'lora'):
            continue
        family = _family(value)
        if family:
            result['base_model'] = family[0]
            break
        if key != 'ss_sd_model_name' and '/' not in value:
            result.setdefault('base_model', value)
    if 'base_model' not in result and (family := _family(filename)):
        result['base_model'] = family[0]
    title = sites._text(meta.get('modelspec.title'))
    if title:
        result['model_name'] = title
    for key in ('modelspec.trigger_phrase', 'trigger_phrase', 'trigger_words', 'trained_words', 'trainedWords'):
        if value := meta.get(key):
            words = lora.trigger_words({'trainedWords': value[:16384].replace(';', ',')})
            if words := sites._strings(words, 256):
                result['words'] = words
                break
    return result
