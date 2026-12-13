"""Copy a stopped Miski Wasi database to Atlas using bounded batches."""

import argparse
import os
import sys
import warnings
from getpass import GetPassWarning, getpass
from itertools import islice
from uuid import uuid4

from pymongo import IndexModel, MongoClient
from pymongo.errors import PyMongoError


BATCH_SIZE = 500


class MigrationError(Exception):
    pass


def read_uri(variable: str, prompt: str) -> str:
    uri = os.environ.get(variable)
    if not uri:
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            uri = getpass(prompt)
    if not uri.strip():
        raise MigrationError(f"Falta la URI de {variable}.")
    return uri.strip()


def topology_matches(source: dict, target: dict) -> bool:
    source_process = source.get("topologyVersion", {}).get("processId")
    target_process = target.get("topologyVersion", {}).get("processId")
    if source_process is not None and source_process == target_process:
        return True
    return bool(source.get("primary") and source.get("primary") == target.get("primary")
                and source.get("setName") == target.get("setName"))


def create_options(info: dict) -> dict:
    options = dict(info.get("options", {}))
    if "collation" in options:
        options["collation"] = {key: value for key, value in options["collation"].items() if key != "version"}
    return options


def index_models(collection) -> list[IndexModel]:
    models = []
    for spec in collection.list_indexes():
        if spec["name"] == "_id_":
            continue
        keys = list(spec["key"].items())
        options = {key: value for key, value in spec.items() if key not in ("key", "v", "ns")}
        if "_fts" in spec["key"]:
            text_keys = []
            for name, kind in keys:
                if name == "_fts":
                    text_keys.extend((field, "text") for field in spec["weights"])
                elif name != "_ftsx":
                    text_keys.append((name, kind))
            keys = text_keys
        if "collation" in options:
            options["collation"] = {key: value for key, value in options["collation"].items() if key != "version"}
        models.append(IndexModel(keys, **options))
    return models


def inspect_copy(source_db, target_db) -> list[tuple[dict, int, int, bool]]:
    source_infos = sorted(source_db.list_collections(), key=lambda info: info["name"])
    target_infos = {info["name"]: info for info in target_db.list_collections()}
    plan = []
    for info in source_infos:
        name = info["name"]
        if name.startswith("system."):
            continue
        existing = target_infos.get(name)
        if info["type"] not in ("collection", "view"):
            raise MigrationError(f"Tipo de coleccion no admitido por este migrador: {name!r} ({info['type']}).")
        if existing is not None and existing["type"] != info["type"]:
            raise MigrationError(f"El tipo de {name!r} difiere en el destino.")
        if info["type"] == "view":
            if existing and create_options(existing).get("collation") != create_options(info).get("collation"):
                raise MigrationError(f"La vista {name!r} tiene una collation distinta en el destino.")
            print(f"{name!r}: vista; {'ya existe en el destino' if existing else 'destino ausente'}")
            plan.append((info, 0, 0, existing is not None))
            continue
        source_count = source_db[name].count_documents({})
        target_count = target_db[name].count_documents({}) if existing else 0
        print(f"{name!r}: origen={source_count}, destino={target_count}")
        plan.append((info, source_count, target_count, existing is not None))
    return plan


def copy_collections(source_db, target_db, plan, replace: bool) -> None:
    conflicts = [info["name"] for info, _, count, exists in plan
                 if count or (info["type"] == "view" and exists)]
    if conflicts and not replace:
        raise MigrationError(f"Destino ocupado en {', '.join(map(repr, conflicts))}. Usa otra base o --replace.")

    staged = {}
    migration_id = uuid4().hex
    try:
        for position, (info, count, _, _) in enumerate(plan):
            if info["type"] == "view":
                continue
            name = info["name"]
            temporary_name = f"_miski_migration_{migration_id}_{position}"
            temporary = target_db.create_collection(temporary_name, **create_options(info))
            staged[name] = temporary
            with source_db[name].find({}).batch_size(BATCH_SIZE) as cursor:
                while documents := list(islice(cursor, BATCH_SIZE)):
                    temporary.insert_many(documents, ordered=True)
            indexes = index_models(source_db[name])
            if indexes:
                temporary.create_indexes(indexes)
            if temporary.count_documents({}) != count:
                raise MigrationError(f"El conteo de la copia temporal de {name!r} difiere del origen.")

        for info, _, _, exists in plan:
            name = info["name"]
            if info["type"] == "view":
                continue
            if exists and not replace and target_db[name].count_documents({}, limit=1):
                raise MigrationError(f"El destino {name!r} recibio datos durante la migracion.")
            staged[name].rename(name, dropTarget=replace or exists)
            del staged[name]

        for info, _, _, exists in plan:
            if info["type"] == "view":
                if exists:
                    options = create_options(info)
                    target_db.command("collMod", info["name"], viewOn=options["viewOn"], pipeline=options.get("pipeline", []))
                else:
                    target_db.create_collection(info["name"], **create_options(info))

        verified_collections = 0
        for info, count, _, _ in plan:
            name = info["name"]
            if info["type"] == "collection":
                copied = target_db[name].count_documents({})
                print(f"Verificacion {name!r}: origen={count}, destino={copied}")
                if source_db[name].count_documents({}) != count or copied != count:
                    raise MigrationError(f"El conteo verificado no coincide en {name!r}.")
                verified_collections += 1
        print(f"Colecciones verificadas: {verified_collections}.")
    finally:
        for temporary in staged.values():
            try:
                temporary.drop()
            except PyMongoError:
                print(f"No se pudo limpiar la coleccion temporal {temporary.name!r}.", file=sys.stderr)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Copia una base MongoDB local a Atlas. Solo consulta conteos por defecto."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Muestra el plan sin escribir (por defecto).")
    mode.add_argument("--apply", action="store_true", help="Copia documentos, vistas e indices; verifica conteos.")
    parser.add_argument("--replace", action="store_true", help="Con --apply, autoriza sustituir destinos existentes.")
    parser.add_argument("--source-db", default=os.environ.get("MONGO_SOURCE_DB", "miski_wasi"))
    parser.add_argument("--target-db", default=os.environ.get("MONGO_DB_NAME", "miski_wasi"))
    args = parser.parse_args(argv)
    if args.replace and not args.apply:
        parser.error("--replace requiere --apply.")
    if {args.source_db, args.target_db} & {"admin", "config", "local"}:
        parser.error("Elige bases de datos de aplicacion.")

    try:
        source_uri = read_uri("MONGO_SOURCE_URI", "URI de MongoDB local: ")
        target_uri = read_uri("MONGO_ATLAS_URI", "URI de MongoDB Atlas: ")
        with (
            MongoClient(source_uri, serverSelectionTimeoutMS=10000) as source,
            MongoClient(target_uri, serverSelectionTimeoutMS=10000) as target,
        ):
            same_database = args.source_db == args.target_db and (
                source_uri == target_uri or topology_matches(source.admin.command("hello"), target.admin.command("hello"))
            )
            if same_database:
                raise MigrationError("El origen y el destino son la misma base de datos.")
            print("Aplicacion de migracion" if args.apply else "Simulacion: solo lectura")
            source_db, target_db = source[args.source_db], target[args.target_db]
            plan = inspect_copy(source_db, target_db)
            if args.apply:
                copy_collections(source_db, target_db, plan, args.replace)
    except (GetPassWarning, EOFError):
        print("Usa una terminal interactiva o las variables MONGO_SOURCE_URI y MONGO_ATLAS_URI.", file=sys.stderr)
        return 1
    except MigrationError as error:
        print(error, file=sys.stderr)
        return 1
    except (PyMongoError, ValueError) as error:
        print(f"Fallo de MongoDB ({type(error).__name__}); revisa conexion, acceso e indices.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
