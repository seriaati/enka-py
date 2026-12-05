from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any, Literal, overload

from loguru import logger

from ..assets.data import TextMap
from ..assets.gi.manager import GI_ASSETS
from ..constants.common import DEFAULT_MAX_RETRIES, DEFAULT_TIMEOUT, GI_API_URL
from ..constants.gi import CHARACTER_RARITY_MAP
from ..enums.gi import Element, FightPropType, Language
from ..errors import AssetKeyError, WrongUIDFormatError
from ..models.gi import Constellation, Costume, Icon, Namecard, ShowcaseResponse
from ..models.gi.build import Build
from .base import BaseClient

if TYPE_CHECKING:
    from ..models.enka.owner import Owner, OwnerInput
    from ..models.gi.character import Artifact, Character, Weapon
    from ..models.gi.player import Player, ShowcaseCharacter
    from .cache import BaseTTLCache

__all__ = ("GenshinClient",)


class GenshinClient(BaseClient):
    """The main client to interact with the Enka Network Genshin Impact API.

    Args:
        lang: The language to use for the client, defaults to Language.ENGLISH.
        headers: The headers to use for the client, defaults to None.
        cache: The cache to use for the client, defaults to None.
        timeout (int): The timeout for the client, defaults to DEFAULT_TIMEOUT.
        auto_update_assets (bool): Whether to update assets when a response has data that is
            missing from them, defaults to True.
        max_retries (int): The number of times to retry a request when Enka or the game
            servers time out (504), defaults to DEFAULT_MAX_RETRIES, 0 disables retrying.
    """

    def __init__(  # ruff: ignore[too-many-arguments]
        self,
        lang: Language | str = Language.ENGLISH,
        *,
        headers: dict[str, Any] | None = None,
        cache: BaseTTLCache | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        auto_update_assets: bool = True,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        super().__init__(
            headers=headers,
            cache=cache,
            timeout=timeout,
            auto_update_assets=auto_update_assets,
            max_retries=max_retries,
        )

        self._lang = self._convert_lang(lang)
        self._assets = GI_ASSETS

    def _convert_lang(self, lang: Language | str) -> Language:
        if not isinstance(lang, Language):
            try:
                lang = Language(lang)
            except ValueError as e:
                available_langs = ", ".join(lang.value for lang in Language)
                msg = f"Invalid language: {lang}, must be one of {available_langs}"
                raise ValueError(msg) from e

        return lang

    @property
    def lang(self) -> Language:
        return self._lang

    @lang.setter
    def lang(self, lang: Language | str) -> None:
        self._lang = self._convert_lang(lang)
        self._text_map = TextMap(self._lang, self._assets.text_map)

    async def __aenter__(self) -> GenshinClient:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        return await super().__aexit__(exc_type, exc_val, exc_tb)

    def _post_process_player(self, player: Player) -> None:
        try:
            namecard_icon = self._assets.namecard_data[str(player.namecard_id)]["Icon"]
            player.namecard = Namecard(ui_path=namecard_icon)
        except AssetKeyError:
            logger.error(
                f"Namecard data not found for {player.namecard_id}, consider calling update_assets()"
            )
            self._missing_assets = True

        profile_picture_id = str(player.profile_picture_id)
        try:
            if len(profile_picture_id) == 8:
                profile_picture_icon = self._assets.character_data[profile_picture_id][
                    "SideIconName"
                ]
            else:
                profile_picture_icon = (
                    self._assets.pfps_data[profile_picture_id]["IconPath"]
                    .replace("AvatarIcon", "AvatarIcon_Side")
                    .replace("_Circle", "")
                )
            player.profile_picture_icon = Icon(
                side_icon_ui_path=profile_picture_icon, is_costume="Costume" in profile_picture_icon
            )
        except AssetKeyError:
            logger.error(
                f"Profile picture data not found for {player.profile_picture_id}, consider calling update_assets()"
            )
            self._missing_assets = True

    def _post_process_showcase_character(self, showcase_character: ShowcaseCharacter) -> None:
        if showcase_character.costume_id is None:
            return

        try:
            costume_data = self._assets.character_data[str(showcase_character.id)].get("Costumes")
            if costume_data is not None:
                showcase_character.costume = Costume(
                    id=showcase_character.costume_id,
                    data=costume_data[str(showcase_character.costume_id)],
                )
        except KeyError:
            logger.error(
                f"Costume data not found for {showcase_character.costume_id}, consider calling update_assets()"
            )
            self._missing_assets = True

    def _post_process_weapon(self, weapon: Weapon) -> None:
        # Look up the name by ID, saved builds can carry stale nameTextMapHash values
        weapon_data = self._assets.weapons_data.get(str(weapon.item_id))
        if weapon_data is None:
            logger.error(
                f"Weapon data not found for {weapon.item_id}, consider calling update_assets()"
            )
            self._missing_assets = True
            weapon_data = {}

        weapon.name = self._text_map[weapon_data.get("nameTextMapHash", weapon.name)]
        for stat in weapon.stats:
            stat.name = self._text_map[stat.type.value]

    def _post_process_talents(self, c: Character, data: dict[str, Any]) -> None:
        for talent in c.talents:
            try:
                talent_data = self._assets.talents_data[str(talent.id)]
                talent.name = self._text_map[talent_data["nameTextMapHash"]]
                talent.icon = f"https://enka.network/ui/{talent_data['icon']}.png"
                if c.talent_extra_level_map:
                    proud_map: dict[str, int] = data["ProudMap"]
                    proud_id = proud_map.get(str(talent.id))
                    if proud_id is None:
                        continue
                    if extra_level := c.talent_extra_level_map.get(str(proud_id), 0):
                        talent.level += extra_level
                        talent.is_upgraded = True
            except AssetKeyError:
                logger.error(
                    f"Talent data not found for {talent.id}, consider calling update_assets()"
                )
                self._missing_assets = True

    def _post_process_artifact(self, artifact: Artifact) -> None:
        data = self._assets.artifacts_data.get("Items", {}).get(str(artifact.id))
        set_id = data["SetId"] if data else None
        set_name_data = self._assets.artifacts_data.get("Sets", {}).get(str(set_id))

        if set_name_data is None:
            logger.error(
                f"Artifact data not found for {artifact.id}, consider calling update_assets()"
            )
            self._missing_assets = True
        else:
            artifact.set_name = self._text_map[set_name_data["Name"]]

        # Look up the name by ID, saved builds can carry stale nameTextMapHash values
        item_data = self._assets.artifact_items_data.get("Items", {}).get(str(artifact.id), {})
        artifact.name = self._text_map[item_data.get("nameTextMapHash", artifact.name)]
        artifact.main_stat.name = self._text_map[artifact.main_stat.type.value]

        for stat in artifact.sub_stats:
            stat.name = self._text_map[stat.type.value]

    def _post_process_constellations(self, c: Character, data: dict[str, Any]) -> None:
        all_consts: list[dict[str, str]] = []
        for const_id, const in self._assets.consts_data.items():
            if any(const["icon"] in c_ for c_ in data["Consts"]):
                const["id"] = const_id
                all_consts.append(const)

        consts: list[Constellation] = []
        for const in all_consts:
            const_id = const["id"]
            try:
                name = self._text_map[const["nameTextMapHash"]]
            except AssetKeyError:
                logger.error(
                    f"Constellation data not found for {const_id}, consider calling update_assets()"
                )
                continue

            consts.append(
                Constellation(
                    id=int(const_id),
                    name=name,
                    icon=f"https://enka.network/ui/{const['icon']}.png",
                    unlocked=any(const_id == str(c.id) for c in c.constellations),
                )
            )
        c.constellations = consts

    def _post_process_character(self, c: Character) -> None:
        is_no_element_traveler = c.skill_depot_id in {501, 701}
        is_traveler = c.id in {10000005, 10000007}
        is_manekin = c.id in {10000117, 10000118}
        characer_id = f"{c.id}-{c.skill_depot_id}" if is_traveler or is_manekin else str(c.id)

        try:
            data = self._assets.character_data[characer_id]
        except AssetKeyError:
            logger.error(
                f"Character data not found for {characer_id}, consider calling update_assets()"
            )
            self._missing_assets = True
            return

        # name
        character_name_text_map_hash = data["NameTextMapHash"]
        c.name = self._text_map[character_name_text_map_hash]

        # icon
        side_icon_name = data["SideIconName"]
        c.icon = Icon(side_icon_ui_path=side_icon_name)

        # constellations
        if not is_no_element_traveler:
            self._post_process_constellations(c, data)

        # talents
        self._post_process_talents(c, data)

        # talent order
        c.talent_order = data["SkillOrder"]

        # element
        c.element = Element(data["Element"])

        # rarity
        c.rarity = CHARACTER_RARITY_MAP[data["QualityType"]]

        # namecard
        ui_path = data.get("NamecardIcon")
        if ui_path is not None:
            c.namecard = Namecard(ui_path=ui_path)

        # costume
        if c.costume_id is not None:
            costume_data = data.get("Costumes")
            if costume_data is not None:
                try:
                    c.costume = Costume(id=c.costume_id, data=costume_data[str(c.costume_id)])
                except KeyError:
                    logger.error(
                        f"Costume data not found for {c.costume_id}, consider calling update_assets()"
                    )
                    self._missing_assets = True

        # weapon
        weapon = c.weapon
        self._post_process_weapon(weapon)

        # artifacts
        for artifact in c.artifacts:
            self._post_process_artifact(artifact)

        # stats
        for stat_type, stat in c.stats.items():
            if not isinstance(stat_type, FightPropType):
                continue
            stat.name = self._text_map.get(stat_type.name)

    def _post_process_showcase(self, showcase: ShowcaseResponse) -> None:
        self._missing_assets = False

        # player
        self._post_process_player(showcase.player)

        # showcase characters
        for character in showcase.player.showcase_characters:
            self._post_process_showcase_character(character)

        # characters
        for character in showcase.characters:
            self._post_process_character(character)

    async def start(self) -> None:
        await super().start()
        await self._assets.load(self.session)
        self._text_map = TextMap(self.lang, self._assets.text_map)

    async def update_assets(self) -> None:
        """Update game assets."""
        logger.info("Updating GI assets")
        await self._assets.update(self.session)
        self._text_map = TextMap(self.lang, self._assets.text_map)
        logger.info("GI assets updated")

    @overload
    async def fetch_showcase(
        self, uid: str | int, *, info_only: bool = False, raw: Literal[False] = False
    ) -> ShowcaseResponse: ...
    @overload
    async def fetch_showcase(
        self, uid: str | int, *, info_only: bool = False, raw: Literal[True] = True
    ) -> dict[str, Any]: ...
    async def fetch_showcase(
        self, uid: str | int, *, info_only: bool = False, raw: bool = False
    ) -> ShowcaseResponse | dict[str, Any]:
        """Fetch the player showcase of the given UID.

        Args:
            uid: The UID of the user.
            info_only: Whether to only fetch player info, defaults to False.
            raw: Whether to return the raw data, defaults to False.

        Returns:
            The parsed or raw showcase data.
        """
        if not str(uid).isdigit():
            raise WrongUIDFormatError

        url = GI_API_URL.format(uid)
        if info_only:
            url += "?info"

        data = await self._request(url)
        if raw:
            return data

        showcase = self.parse_showcase(data)
        if self._should_update_assets(self._assets):
            await self.update_assets()
            showcase = self.parse_showcase(data)
        return showcase

    def parse_showcase(self, data: dict[str, Any]) -> ShowcaseResponse:
        """Parse the given showcase data.

        Args:
            data: The showcase data.

        Returns:
            The parsed showcase response.
        """
        data = copy.deepcopy(data)
        showcase = ShowcaseResponse(**data)
        self._post_process_showcase(showcase)
        return showcase

    def parse_builds(self, data: dict[str, Any]) -> dict[str, list[Build]]:
        """Parse the given builds data.

        Args:
            data: The builds data, as returned by `fetch_builds` with `raw=True`.

        Returns:
            Character ID to list of builds mapping.
        """
        self._missing_assets = False
        result: dict[str, list[Build]] = {}

        for key, builds in copy.deepcopy(data).items():
            result[key] = []
            for build in builds:
                build_ = Build(**build)
                self._post_process_character(build_.character)
                result[key].append(build_)

        return result

    @overload
    async def fetch_builds(
        self, owner: Owner | OwnerInput, *, raw: Literal[False] = False
    ) -> dict[str, list[Build]]: ...
    @overload
    async def fetch_builds(
        self, owner: Owner | OwnerInput, *, raw: Literal[True] = True
    ) -> dict[str, Any]: ...
    async def fetch_builds(
        self, owner: Owner | OwnerInput, *, raw: bool = False
    ) -> dict[str, list[Build]] | dict[str, Any]:
        """Fetch the character builds of the given owner.

        Args:
            owner: The owner of the builds.
            raw: Whether to return the raw data, defaults to False.

        Returns:
            Character ID to list of builds mapping, or the raw builds data.
        """
        data = await self._request_profile(owner)
        if raw:
            return data

        result = self.parse_builds(data)
        if self._should_update_assets(self._assets):
            await self.update_assets()
            result = self.parse_builds(data)
        return result
