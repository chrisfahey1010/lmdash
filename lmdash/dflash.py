"""DFlash GGUF pairing. No engine flags or executable probes here."""
from pathlib import Path
import re


SHAPES = {'fc.weight', 'markov_w1.weight', 'selector_hidden.weight',
          'selector_predecessor.weight', 'selector_successor.weight'}
FIELDS = {'dflash.block_size', 'dflash.selector_rank', 'dflash.selector_top_k',
          'dflash.conv_kernel_size', 'dflash.conv_group_size', 'lilicorr.hidden_size'}


def local_drafter(model_path, path):
    folder = Path(model_path).parent
    file = Path(path)
    return (file.is_absolute() and file.parent in (folder, folder / 'dflash')
            and file.suffix.casefold() == '.gguf' and file != Path(model_path))


def _family(info):
    words = re.findall(r'[a-z0-9]+', info.get('general.name', '').casefold())
    return [w for w in words if w not in ('assistant', 'dflash', 'dflash2', 'draft', 'drafter')]


def match(target, draft):
    """Require family and structural evidence, never just a nearby filename."""
    arch = target.get('general.architecture')
    width = target.get(f'{arch}.embedding_length')
    layers = draft.get('dflash.target_layers')
    block = draft.get('dflash.block_size', 16)  # legacy DFlash default
    if (not arch or not width or not layers or draft.get('general.architecture') != 'dflash'
            or not _family(target) or _family(target) != _family(draft)
            or draft.get('split.count', 1) != 1 or not 2 <= block <= 65536
            or draft.get('dflash.embedding_length') != width
            or len(set(layers)) != len(layers) or max(layers) >= target.get(f'{arch}.block_count', 0)
            or draft.get('fc.weight') != [width * len(layers), width]
            or 'markov_w1.weight' in draft or 'lilicorr.hidden_size' in draft):
        return None
    vocab = target.get('vocab_size')
    if vocab and draft.get('vocab_size', vocab) != vocab:
        return None
    variant = 'dflash'
    if any(key.startswith(('selector_', 'dflash.selector_')) for key in draft):
        rank = draft.get('dflash.selector_rank')
        previous = draft.get('selector_predecessor.weight', [])
        top_k = draft.get('dflash.selector_top_k', 0)
        if (not rank or not top_k or top_k * (top_k + 1) > width or not draft.get('dflash.block_size')
                or not draft.get('dflash.conv_kernel_size') or not draft.get('dflash.conv_group_size')
                or draft.get('selector_hidden.weight') != [width, rank]
                or len(previous) != 2 or previous[0] != rank or (vocab and previous[1] != vocab)
                or draft.get('selector_successor.weight') != previous):
            return None
        variant = 'dflash2'
    return dict(variant=variant, max_tokens=min(64, block - 1))
