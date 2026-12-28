"""Typed business operations, content-addressed files and the standalone adapter CLI."""
import argparse
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import uuid



class Fault(RuntimeError):
    def __init__(self, kind, code):
        super().__init__(code)
        self.kind, self.code = kind, code


def loads(raw):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError('Duplicate JSON field')
        return obj

    def invalid(value):
        raise ValueError(f'Invalid JSON constant {value}')

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)


SCHEMA = loads(Path(__file__).with_name('contract.schema.json').read_text())


@lru_cache
def validator(name):
    from jsonschema import Draft202012Validator
    return Draft202012Validator({'$defs': SCHEMA['$defs'], '$ref': '#/$defs/' + name})


def validate(name, obj):
    error = next(validator(name).iter_errors(obj), None)
    if error:
        # Never interpolate adapter data (which may include private probe inputs).
        raise ValueError(f'Invalid {name} at {error.json_path}: {error.validator}')
    return obj


def digest(path):
    with Path(path).open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def canonical(data):
    return json.dumps(data, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()


def fingerprint(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def relative(root, name):
    if (not isinstance(name, str) or not re.fullmatch('[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*', name)
            or any(part in ('.', '..') for part in name.split('/'))):
        raise ValueError('Unsafe artifact path')
    path = Path(root)
    for part in PurePosixPath(name).parts:
        path /= part
        if path.is_symlink():
            raise ValueError('Symbolic links cannot be used as evidence')
    return path


def references(obj):
    if isinstance(obj, dict):
        if set(obj) == {'path', 'sha256'}:
            yield obj
        else:
            for value in obj.values():
                yield from references(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from references(item)


@dataclass
class Context:
    inputs: Path
    outputs: Path
    profile: dict
    device: object = None

    def file(self, name):
        return relative(self.outputs, name)

    def ref(self, name):
        path = self.file(name)
        if not path.is_file():
            raise ValueError('Missing or non-regular artifact')
        return {'path': name, 'sha256': digest(path)}

    def verify(self, ref, *, output=False):
        validate('file', ref)
        path = relative(self.outputs if output else self.inputs, ref['path'])
        if not path.is_file() or digest(path) != ref['sha256']:
            raise ValueError('Artifact absent or has changed: ' + ref['path'])
        return path

    def read(self, ref):
        return loads(self.verify(ref).read_text(encoding='utf-8'))

    def write(self, name, obj):
        path = self.file(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical(obj) + b'\n')
        return self.ref(name)


def message(app_id, op, payload):
    return validate('request', dict(protocol=1, appId=app_id, op=op, requestId=uuid.uuid4().hex,
                                    input=payload))


def invoke(req, context, handlers):
    validate('request', req)
    if req['appId'] != context.profile['appId']:
        raise ValueError('Unregistered application')
    for ref in references(req['input']):
        context.verify(ref)
    response = {key: req[key] for key in ('op', 'protocol', 'requestId', 'appId')}
    try:
        fn = handlers.get(req['op']) if isinstance(handlers, dict) else getattr(handlers, req['op'], None)
        if fn is None:
            raise Fault('invalid', 'UNSUPPORTED_OPERATION')
        response['output'] = fn(context, req['input'])
        for ref in references(response['output']):
            context.verify(ref, output=True)
    except Fault as error:
        response['error'] = {'kind': error.kind, 'code': error.code}
    return validate('response', response)


def verify_response(req, response):
    validate('response', response)
    if any(response[k] != req[k] for k in ('op', 'protocol', 'requestId', 'appId')):
        raise ValueError('Mismatched operation identity')
    if 'error' in response:
        raise Fault(**response['error'])
    return response['output']


def load_profile(app_id):
    if not re.fullmatch('[a-z][a-z0-9_-]{0,47}', app_id):
        raise ValueError('Invalid application key')
    profile = validate('profile', loads(relative('.', f'ci/apps/{app_id}.json').read_text()))
    if profile['appId'] != app_id or (not profile['records'] and profile['reuse'] != 'never'):
        raise ValueError('Inconsistent application profile')
    return profile


def serve(handlers):
    parser = argparse.ArgumentParser()
    for flag in ('request', 'response', 'inputs', 'outputs'):
        parser.add_argument('--' + flag, type=Path, required=True)
    args = parser.parse_args()
    req = validate('request', loads(args.request.read_text(encoding='utf-8')))
    ctx = Context(args.inputs, args.outputs, load_profile(req['appId']))
    output = invoke(req, ctx, handlers[req['appId']])
    with args.response.open('xb') as file:
        file.write(canonical(output) + b'\n')
