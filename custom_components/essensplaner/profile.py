"""Profile preferences (1.5.1): diet, allergies, cuisines, flavours, kitchen devices,
cooking days and time limits ("Dein Geschmack", "Essen", "Dein Plan" in the panel's ⚙️).

Pure rules on a recipe dict (name, tags, ingredients [{name, category}], steps):

- recipe_diet(): vegan, vegetarisch, pescetarisch or fleisch (tags first, else the
  ingredients),
- recipe_allergens(): the allergens of the ingredients (a keyword table on the folded
  words; "Reis" / "Eis" are no egg, "Kokosmilch" no milk, "laktosefrei" no lactose …),
- recipe_devices(): what the recipe needs – groups of alternatives ("im Ofen oder in der
  Mikrowelle" is satisfied by either),
- recipe_cuisines() / recipe_flavors(): soft hints for the ranking,
- profile_filter(): the hard rules (diet, allergies, excluded ingredients, missing
  devices) with German reasons, profile_score(): the soft boost of liked cuisines and
  flavours.

The analysis of a recipe is cached per recipe signature (name, tags, ingredients, steps).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
import re
from typing import Any
import unicodedata

from .ingredients import (
    _KEYWORDS,
    fold,
    guess_category,
    ingredient_key,
    is_nonfood_category,
    is_pantry_item,
)

# --------------------------------------------------------------------------------------
# Choices (the option values; German labels: options_schema.CHOICE_LABELS_DE)
# --------------------------------------------------------------------------------------
DIET_ALL = "alles"
DIET_FLEXI = "flexitarisch"
DIET_PESCE = "pescetarisch"
DIET_VEGGIE = "vegetarisch"
DIET_VEGAN = "vegan"
DIETS = [DIET_ALL, DIET_FLEXI, DIET_PESCE, DIET_VEGGIE, DIET_VEGAN]
DEFAULT_DIET = DIET_ALL

# what a recipe is (recipe_diet())
RECIPE_MEAT = "fleisch"
RECIPE_FISH = "pescetarisch"
RECIPE_VEGGIE = "vegetarisch"
RECIPE_VEGAN = "vegan"
_RECIPE_RANK = {RECIPE_MEAT: 0, RECIPE_FISH: 1, RECIPE_VEGGIE: 2, RECIPE_VEGAN: 3}
_DIET_NEEDS = {DIET_ALL: 0, DIET_FLEXI: 0, DIET_PESCE: 1, DIET_VEGGIE: 2, DIET_VEGAN: 3}
# flexitarian: at most this many meat dishes per week in the auto plan
FLEXI_MEAT_PER_WEEK = 2

ALLERGENS = [
    "gluten",
    "laktose",
    "ei",
    "nuesse",
    "erdnuesse",
    "fisch",
    "krebstiere",
    "soja",
    "sellerie",
    "senf",
    "sesam",
]
CUISINES = [
    "deutsch",
    "italienisch",
    "asiatisch",
    "mexikanisch",
    "griechisch",
    "indisch",
    "orientalisch",
    "franzoesisch",
    "amerikanisch",
    "spanisch",
]
FLAVORS = ["herzhaft", "wuerzig", "scharf", "mild", "suess", "frisch", "deftig", "cremig"]
DEVICE_OVEN = "backofen"
DEVICE_STOVE = "herd"
DEVICE_MICROWAVE = "mikrowelle"
DEVICE_AIRFRYER = "heissluftfritteuse"
DEVICE_GRILL = "grill"
DEVICE_MIXER = "kuechenmaschine"
DEVICE_PRESSURE = "schnellkochtopf"
DEVICE_SLOW = "slowcooker"
DEVICE_RACLETTE = "raclette"
DEVICE_FONDUE = "fondue"
DEVICE_WAFFLE = "waffeleisen"
DEVICES = [
    DEVICE_OVEN,
    DEVICE_STOVE,
    DEVICE_MICROWAVE,
    DEVICE_AIRFRYER,
    DEVICE_GRILL,
    DEVICE_MIXER,
    DEVICE_PRESSURE,
    DEVICE_SLOW,
    DEVICE_RACLETTE,
    DEVICE_FONDUE,
    DEVICE_WAFFLE,
]
DEFAULT_KITCHEN = [DEVICE_OVEN, DEVICE_STOVE, DEVICE_MICROWAVE]
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_COOK_DAYS = list(WEEKDAYS)
# minutes of the time limits (0 = egal); the panel offers these, the option takes 0–240
TIME_CHOICES = [0, 15, 20, 30, 45, 60, 90]
TIME_RANGE = (0, 240)

# German names for the reasons and the AI payload
ALLERGEN_NAMES = {
    "gluten": "Gluten",
    "laktose": "Laktose",
    "ei": "Ei",
    "nuesse": "Nüsse",
    "erdnuesse": "Erdnüsse",
    "fisch": "Fisch",
    "krebstiere": "Krebstiere",
    "soja": "Soja",
    "sellerie": "Sellerie",
    "senf": "Senf",
    "sesam": "Sesam",
}
DEVICE_NAMES = {
    DEVICE_OVEN: "Backofen",
    DEVICE_STOVE: "Herd",
    DEVICE_MICROWAVE: "Mikrowelle",
    DEVICE_AIRFRYER: "Heißluftfritteuse",
    DEVICE_GRILL: "Grill",
    DEVICE_MIXER: "Küchenmaschine",
    DEVICE_PRESSURE: "Schnellkochtopf",
    DEVICE_SLOW: "Slow Cooker",
    DEVICE_RACLETTE: "Raclette",
    DEVICE_FONDUE: "Fondue",
    DEVICE_WAFFLE: "Waffeleisen",
}
DIET_NAMES = {
    DIET_ALL: "Keine Einschränkungen",
    DIET_FLEXI: "Flexitarisch (wenig Fleisch)",
    DIET_PESCE: "Pescetarisch",
    DIET_VEGGIE: "Vegetarisch",
    DIET_VEGAN: "Vegan",
}
CUISINE_NAMES = {
    "deutsch": "Deutsch / Hausmannskost",
    "italienisch": "Italienisch",
    "asiatisch": "Asiatisch",
    "mexikanisch": "Mexikanisch",
    "griechisch": "Griechisch",
    "indisch": "Indisch",
    "orientalisch": "Orientalisch",
    "franzoesisch": "Französisch",
    "amerikanisch": "Amerikanisch",
    "spanisch": "Spanisch",
}
FLAVOR_NAMES = {
    "herzhaft": "herzhaft",
    "wuerzig": "würzig",
    "scharf": "scharf",
    "mild": "mild",
    "suess": "süß",
    "frisch": "frisch",
    "deftig": "deftig",
    "cremig": "cremig",
}
WEEKDAY_SHORT = {
    "mon": "Mo",
    "tue": "Di",
    "wed": "Mi",
    "thu": "Do",
    "fri": "Fr",
    "sat": "Sa",
    "sun": "So",
}

# --------------------------------------------------------------------------------------
# Food words: what an ingredient contains
# --------------------------------------------------------------------------------------
# kinds of the tables next to the allergens: meat, fish and seafood, other animal products
KIND_MEAT = RECIPE_MEAT
KIND_FISH = RECIPE_FISH
KIND_ANIMAL = "tierisch"


def _words(
    part: str = "", start: str = "", end: str = "", word: str = ""
) -> tuple[tuple[str, str], ...]:
    """Folded words of a table with their mode: "part" (anywhere in a word), "start" / "end"
    of a word, "word" (the whole word)."""
    modes = (("part", part), ("start", start), ("end", end), ("word", word))
    return tuple((w, mode) for mode, words in modes for w in words.split())


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


def _any(words: str, *patterns: str) -> re.Pattern[str]:
    """One pattern for all the words and patterns."""
    return re.compile("|".join([*words.split(), *patterns]))


@dataclass(frozen=True)
class _Table:
    """The words of one kind. `other`: words that look like it but are another thing
    ("Muskatnuss"); `free`: the same thing without it ("Reisnudeln", "Hafersahne");
    `phrases`: several words in a row."""

    words: tuple[tuple[str, str], ...]
    other: re.Pattern[str] | None = None
    free: re.Pattern[str] | None = None
    phrases: tuple[str, ...] = ()


# crustaceans and molluscs: who is allergic to one mostly avoids the other, too
_SEAFOOD = _words(
    part="garnele shrimp scampi scampo prawn crevette krabbe krebs hummer languste langustine"
    " langostin kaisergranat gamba muschel tintenfisch calamar kalamar oktopus octopus pulpo krake"
    " meeresfruecht meeresfrucht krustentier seafood vongole cozze weinbergschnecke meeresschnecke surimi"
    " bouillabaisse krupuk kroepoek lobster carabinero crayfish oyster scallop abalone seeigel"
    " bisque chipiron percebes krill auster sepia kalmar squid",
    start="crab",
    word="sepien trassi belacan granat ebi clam clams moules schnecke schnecken escargots",
)
_SEAFOOD_OTHER = (
    "muschelnudel",
    "muschelpasta",
    "krebsrot",
    r"austern(?:pilz|seitling)\w*",
    r"\w+(?<!lachs)(?:ersatz(?:produkte?)?|alternativen?)$",
)
_SEAFOOD_PHRASES = ("frutti di mare", "black tiger", "tom yum", "tom yam", "surf and turf")
_FISH_ONLY = _words(
    part="fisch lachs kabeljau forelle hering matjes makrele sardelle sardine anchov zander hecht"
    " scholle dorsch pangasius tilapia barsch karpfen heilbutt steinbutt seehecht dorade"
    " kaviar schlemmerfilet saibling bonito seezunge rotzunge seeteufel steinbeisser flunder"
    " flussaal"
    " rollmops rollmoeps schillerlocke bueckling sprotte branzino rotbarbe snapper raeucheraal"
    " surimi bouillabaisse"
    " limande merluza bacalao bacalhau stockfisch goldbrasse meerbrasse rotbrasse zahnbrasse"
    " barramundi kingfish pollack pollock meeraesche wittling escolar seewolf kliesche"
    " maraene boquerones ansjovis katfisch capelin masago tobiko"
    " ceviche kibbeling tarama worcester worchester dashi katsuobushi furikake bottarga garum"
    " sushi sashimi nigiri onigiri temaki unagi gravlax puttanesca tapenade",
    start="aal tuna tonno tonnat felchen skrei fish hoki stoerfilet haisteak rochenfl",
    end="wels felchen",
    word="renke renken rogen salmon brasse brassen leng lengfilet stoer keta ikura maki stint"
    " stinte rochen hai schleie schleien gravad graved lodde lodden lumb quappe huchen aesche"
    " fumet",
)
_FISH_OTHER = (
    "lachsfarben",
    "fischheber",
    "fischgewuerz",
    "fischfrei",
    "fischig",
    # not "Lachsersatz": dyed pollack
    r"\w+(?<!lachs)(?:ersatz(?:produkte?)?|alternativen?)$",
    # the loin of pork, lamb or veal
    r"(?:lamm|schweine?|kalbs?|rinder?|rinds|puten|hirsch|reh|kaninchen|hasen)lachs\w*",
    r"lachsschinken\w*",
    r"sushi(?:reis|ingwer|essig|matte|messer|algen|nori)\w*",
)
_FISH_PHRASES = (
    "nam pla",
    "nuoc mam",
    "loup de mer",
    "caesar dressing",
    "caesar sauce",
    "mahi mahi",
    "poke bowl",
)
_FISH_FREE = r"(?:karotten|moehren)lachs"

_MEAT = _words(
    part="fleisch haehnchen huehnchen huhn huehner chicken truthahn schwein kaninchen speck"
    " bacon schinken salami wurst wuerst chorizo kassler kasseler leber steak schnitzel"
    " gulasch geschnetzelt frikadelle bulette nugget cevap doener gyros pancetta prosciutto"
    " mortadella pastrami corned roastbeef tafelspitz maultasche gelatine eisbein haxe"
    " rippchen spareribs kotelett gefluegel wildfond wildragout wildbret bolognese carbonara"
    " cabanos kabanos krakauer merguez nduja guanciale sucuk sujuk entrecote ribeye bresaola"
    " kebab kebap koefte kofta schawarma shawarma schaschlik souvlaki bifteki pastirma lyoner"
    " debrecziner debreziner landjaeger pfefferbeisser kaminwurz salsicc andouille brisket"
    " beinscheibe poularde poulet hendl wachtel fasan frikassee roulade klops koettbullar"
    " kottbullar meatball saltimbocca ossobuco schaeufele suelze presssack presskopf"
    " schwartenmagen saumagen schmalz schwarte ferkel knochen faschiert patties keule"
    " aufschnitt grillfackel bauchscheibe zicklein innereien kutteln chateaubriand"
    " stubenkueken tomahawk beiried cervelat"
    " cheeseburger bratensaft bratenfond tonkatsu goetterspeise gummibaer marshmallow"
    " weingummi fruchtgummi wackelpudding"
    # sausages, ham and dishes of other regions
    " kaesekrainer kaesegriller sobrasada soppressata spianata finocchiona culatello longaniza"
    " saucisse boudin boulette pljeskavica lahmacun soljanka wildente flugente barbarieente"
    " pekingente bauernente hausente zuchtente feldhase wildhase stallhase grillnacken krautwickel"
    " kohlwickel wirsingwickel"
    # cuts and game
    " dickerippe hochrippe querrippe schaelrippe leiterchen innenfilet baeckchen picanha onglet"
    " wammerl geselcht selchfleisch broiler taeubchen damwild rotwild froschschenkel kaenguru"
    " krokodil rillettes straussenfilet",
    # not at the end: "Rente", "Drehen", "Blende", "Knacken"
    start="hack pute ente gans gaense rind kalb lamm hirsch reh lende nacken nieren mett ochse"
    " hueft hasen beef pork elch bison boeuf",
    end="hack rind braten zunge pute puten gans gaense kalb lamm hirsch ochse ochsen mett beef",
    word="wiener wienerle frankfurter nuernberger thueringer regensburger krainer serrano jamon"
    " lardo coppa tatar jerky biltong ribs wings turkey duck ham patty hamburger hotdog hotdogs"
    " aspik grieben filet filets hase carpaccio bries knacker fuet bifi spam fluegel jus taube"
    " tauben gewiegtes pate pastete ragu jambon lomo pollo manzo vitello agnello lardons morcilla"
    " saucisson worscht pinkel knipp braet",
)
_MEAT_PHRASES = (
    "cordon bleu",
    "demi glace",
    "coq au vin",
    "ragout fin",
    "con carne",
    "hot dog",
    "hot dogs",
    "rib eye",
    "osso buco",
    "t bone",
    "dicke rippe",
    "san daniele",
    "lap cheong",
    "foie gras",
    "confit de canard",
    "elsaesser art",
    "pulled pork",
)
_MEAT_OTHER = (
    "fruchtfleisch fleischtomate fleischlos fleischersatz fleischfrei fleischig"
    " huehnerei(?!ntopf) wachtelei(?!ntopf) entenei(?!ntopf) gaenseei(?!ntopf)"
    " wachtelbohne entenmuschel gaensebluemchen hirschhornsalz lammsalat"
    " rindenmulch (?<!t)kleber ochsenherz ochsenauge steaktomate beefsteaktomate beeftomate speckig"
    " speckstein butterschmalz pflanzenschmalz schmalzig zitronenfilet orangenfilet enteis"
    " hackbrett hackmesser hackbeil hackfrucht hackfruecht fleischklopfer fleischwolf"
    " fleischgabel fleischthermometer fleischmesser fleischbrett kaeseaufschnitt gaensehaut"
    " biskuitroulade steakmesser steakpfanne nierenbohne seezunge rotzunge schnitzelpanade"
    " schwammerl",
    r"(?:kokos|kokosnuss|avocado|kuerbis|tomaten|zucchini|auberginen|gurken|melonen)n?fleisch",
    # rolls and sauces for burgers, hot dogs and doener, fries of a steak house
    r"(?:hamburger|hotdogs?|doener|kebab|kebap)(?:broetchen|brot|buns?|semmel|weck|fladen)\w*",
    r"(?:hamburger|hotdogs?|doener|steak|schaschlik|currywurst)(?:so|sa)[su]\w*",
    r"hamburger(?:gurke|relish|kaese)\w*",
    r"steak(?:house|haus)?(?:pommes|frites|fries|wedges|kartoffel|pfeffer|gewuerz)\w*",
    # "Fleischersatz", "Hähnchen-Alternative"
    r"\w+(?:ersatz(?:produkte?)?|alternativen?)$",
    r"rinden?$",
    r"schlamm$",
    r"^hacke(?:n|st)?$",
    r"^hackt$",
    r"^rehydr\w*",
    # "anbraten", "zum Braten", "gebraten": the verb
    r"^(?:ab|an|auf|aus|braun|durch|ein|fertig|gar|glasig|goldbraun|heraus|knusprig|kross|kurz"
    r"|mit|nach|rundum|scharf|ueber|unter|ver|vor|weiter|zu)*braten$",
    r"\w*gebraten$",
    r"\w+?gewuerz",  # "Gyrosgewürz"
)
# dishes that are named like meat but made of plants ("Linsen-Bolognese", "Selleriesteak")
_PLANT_MEAT = "soja|tofu|seitan|tempeh|lupinen?|jackfruit|pflanzen|erbsenprotein"
_PLANT_SLICE = (
    rf"{_PLANT_MEAT}|sellerie|kohlrabi|blumenkohl|zucchini|auberginen?|kuerbis|rotebee?te"
    r"|austernpilz|portobello|kichererbsen|linsen|gruenkern|gemuese|halloumi|nuss"
)
_PLANT_DISH = (
    rf"{_PLANT_SLICE}|pilz|champignon|bohnen|kartoffel|spinat|brokkoli|erbsen|mais|karotten"
    r"|moehren|quinoa|haferflocken|bulgur|gurken|tomaten|melonen|lauch|avocado|radieschen"
    r"|orangen|mango|falafel|kaese|camembert|mozzarella|feta"
)
_MEAT_FREE = (
    rf"(?:{_PLANT_MEAT})(?:hack|wurst|wuerst|fleisch|aufschnitt|salami|filet)",
    # not the cabbage: Kohlrouladen are filled with mince
    rf"(?:{_PLANT_SLICE})(?:schnitzel|steak|medaillon|braten|roulade|hackbraten)",
    r"(?:kohl|kartoffel|pilz)(?:schnitzel|steak)",
    rf"(?:{_PLANT_DISH})(?:bolognese|gulasch|gyros|doener|frikadelle|bulette|boulette|nugget|tatar"
    r"|carpaccio|patty|patties|kebab|kebap|koefte|cevap|wings|geschnetzelt|frikassee|klops"
    r"|schaschlik|carbonara|souvlaki|bifteki)",
    # only at the end: a "Kartoffel-Speck-Pfanne" has bacon
    rf"(?:{_PLANT_DISH}|sonnenblumen|walnuss|kokos|reispapier)n?(?:hack|chorizo|speck|bacon)$",
)

# other animal products (vegan only without them)
_ANIMAL = _words(part="honig gelatine eierlikoer karmin", word="met lab")
_ANIMAL_OTHER = "honigmelone honigtomate honigtau honiggelb"

# pasta of rice, pulses or vegetables, flour of anything but cereals
_GLUTEN_FREE = (
    r"(?:reis|reisband|glas|zucchini|konjak|shirataki|linsen|kichererbsen|mais|soja|sojabohnen"
    r"|mungbohnen|mungobohnen|erbsen|bohnen|edamame|karotten|moehren|rettich|gurken|kohlrabi"
    r"|suesskartoffel|algen|kelp|tapioka)n?"
    r"(?:nudel|spaghett|pasta|penne|fusilli|tagliatelle|linguin|makkaroni|rigatoni|farfalle"
    r"|lasagn|vermicelli|spirelli)",
    r"(?:reis|mais|mandel|kokos|kokosnuss|kichererbsen|kartoffel|johannisbrotkern|johannisbrot"
    r"|guarkern|guar|buchweizen|maniok|cassava|tapioka|kastanien|maronen|linsen|soja|erbsen"
    r"|lupinen|hirse|teff|quinoa|amaranth|bananen|traubenkern|leinsamen|kuerbiskern|nuss"
    r"|haselnuss|walnuss|erdnuss|erdmandel|hanf|sesam|sorghum|bohnen|pfeilwurz|pfeilwurzel"
    r"|sonnenblumenkern|flohsamenschalen)n?mehl",
    r"(?:mais|reis|hirse|buchweizen|polenta|kichererbsen|kokos)griess",
    r"(?:mais|reis)(?:tortilla|waffel|cracker)",
    r"(?:linsen|kichererbsen)(?:waffel|cracker)",
    r"(?:mais|blumenkohl|kichererbsen|hirse)couscous",
    r"kartoffel(?:knoedel|kloss|kloess|teig)",
    r"reis(?:teig|kleie)",
    "maiskleie",
    "tortillachip",
)
_PLANT_MILK = (
    r"(?:kokos|kokosnuss|hafer|soja|mandel|reis|cashew|haselnuss|walnuss|macadamia|dinkel|erbsen"
    r"|hanf|lupinen|pflanzen|quinoa|hirse|buchweizen|pistazien|erdnuss|erdmandel)n?milch",
    r"(?:hafer|soja|pflanzen|lupinen|kokos|mandel|cashew)(?:koch|schlag)?(?:sahne|joghurt|jogurt"
    r"|quark|skyr|kefir|pudding|rahm|schmand)",
    r"(?:pflanzen|soja)butter",
    r"(?:cashew|mandel|soja|pflanzen|hefe|tofu)(?:kaese|frischkaese|mozzarella|parmesan|sahne"
    r"|feta)",
    "reissahne",
)

_ALLERGEN_TABLES: dict[str, _Table] = {
    "gluten": _Table(
        _words(
            part="weizen dinkel roggen gerste hafer gruenkern kamut seitan bulgur couscous griess"
            " graupe freekeh farro triticale urkorn ebly taboul tabboul kleie"
            # pasta and filled dough
            " nudel spaghett spagett hoernli penne fusilli farfalle tagliatelle tagliolini makkaroni maccheroni"
            " rigatoni linguin lasagn tortellini tortelloni ravioli cannelloni pappardelle"
            " orecchiette bucatini conchiglie cavatappi casarecce strozzapreti trofie tortiglioni"
            " paccheri ditalini fettuccine fettucine fregola agnolotti mezzelune vermicelli"
            " mafaldin mafalde conchiglion lumacon lumache mezzemaniche mezzirigatoni gemelli"
            " radiatori"
            " cellentani campanelle malloreddus girasoli capellini reginette gnocchetti"
            " buchstabensuppe frittaten"
            " kritharaki spirelli maultasche gnocchi spaetzle knoepfle flaedle udon ramen teigware"
            " wantan wonton gyoza jiaozi dumpling samosa empanada pierog pirogg pelmeni wareniki"
            " boerek burek lahmacun calzone quiche tartelett teigtasche teigblatt teigblaett"
            " teigplatte teigling teigroll fruehlingsrolle"
            # bread, cakes, biscuits
            " mehl broesel panko panier panade brot broetchen toast baguette ciabatta focaccia"
            " semmel brezel brezn breze pretzel laugen croissant crouton wrap tortilla fladen"
            " wecken bagel brioche panettone pumpernickel knaecke grissini crostini bruschetta zwieback"
            " cracker salzstange salzgebaeck sandwich schrippe stulle burgerbun hamburger"
            " cheeseburger keks cookie brownie biskuit spekulatius plaetzchen donut krapfen churro"
            " eclair windbeutel strudelteig strudelblatt strudelblaett kuchen muffin crepe"
            " tortenboden cantuccini vanillekipferl schneck bienenstich dueruem"
            " poffertjes teigboden teigboed oblate waffel kaiserschmarr"
            " palatschinke pizza backerbse weckle pancake kraecker pinsa piadina tramezzini"
            " filinchen"
            " backmischung kornflocke mehrkorn weetabix printen dominostein nussecke gugelhupf"
            " guglhupf tortelett quarkbaellchen gebaeck kipferl scone doughnut galette bechamel"
            " schmelzflocke khorasan"
            # drinks, sauces, breaded and ready things
            " malz teriyaki shoyu ponzu ketjap kecap hoisin gochujang austernso austernsau sojaso"
            " sojasau soyaso soyasau asiaso asiasau wokso woksau oysterso oystersau tonkatsu"
            " yakitori bulgogi ssamjang okonomiyaki sukiyaki biersosse biersauce maggi nugget boulette fleischkuechle"
            " fleischpflanzerl bratklops koettbullar kottbullar"
            " fischstaebchen schlemmerfilet backfisch backteig tempura frikadelle bulette krokette"
            " cornflakes muesli granola porridge kloss kloess knoedel",
            start="filo phyllo yufka pita pide naan lavash chapati paratha matze",
            end="pita pitas naan pide blini blinis pasta teig bier zopf stuten strudel torte tarte"
            " stollen",
            word="orzo risoni emmer einkorn mie soba somen roti bun buns bao baozi blini blinis"
            " manti"
            " pils pilsner radler koelsch langos ziti rigate berliner amerikaner hoernchen panini"
            " paninis bierteig",
        ),
        other=_any(
            "glutenfrei mehlig buchweizen weinbergschneck meeresschneck schneckengang brotgewuerz"
            " lebkuchengewuerz brotaufstrich brotkorb brotdose brotfrucht mehlbanane nudelgewuerz"
            " hamburgergurke hamburgerrelish hamburgerso hamburgersau knoblauchzopf zwiebelzopf"
            " brotmesser brotbrett brotbackform butterbrotpapier abendbrot pizzatomate"
            " pizzakaese pizzagewuerz pizzaschinken pizzasalami pizzamozzarella pizzakraeuter"
            " pizzasosse pizzasauce pizzastein pizzablech pizzaofen pizzarad pizzaschneider"
            " toaster sandwichmaker sandwichgurke waffeleisen kuchengitter kuchenform"
            " kuchenblech kuchenrost kuchenplatte kuchengewuerz kuchenglasur reibekuchen"
            " reiskuchen muffinform muffinblech muffinfoermchen nudelholz nudelsieb nudelmaschine"
            " schmalz ingwerbier pitahaya pitaya spaghettikuerbis crepepfanne broeselig",
            r"zerbroesel\w*",
            r"(?:nudel|spaghetti)(?:so|sa)[su]\w*",
        ),
        free=_any("", *_GLUTEN_FREE),
        phrases=(
            "wan tan",
            "wan tans",
            "wiener schnitzel",
            "cordon bleu",
            "bami goreng",
            "soja sauce",
            "soja sosse",
            "soy sauce",
            "oyster sauce",
            "asia sauce",
            "asia sosse",
            "mac and cheese",
            "mezze maniche",
            "schwarzwaelder kirsch",
        ),
    ),
    "laktose": _Table(
        _words(
            part="feta milch sahne rahm schmand butter kaese quark joghurt jogurt yoghurt yogurt"
            " skyr mozarell cremefraiche"
            " kefir molke whey mascarpone mozzarella burrata parmesan parmigian pecorino gouda"
            " emmentaler edamer halloumi haloumi ricotta gorgonzola camembert cheddar raclette"
            " cremefine kochcreme pesto bechamel hollandaise bearnaise tzatziki zaziki eiscreme"
            " kaiserschmarr manchego gruyere greyerzer appenzeller tilsiter provolone scamorza"
            " paneer labneh labaneh ayran roquefort mimolette stilton boursin leerdammer taleggio"
            " asiago maasdamer jarlsberg havarti fontina stracciatella manouri philadelphia"
            " obatzt obatzd obazd limburger romadur reblochon vacherin morbier cambozola handkaes"
            " babybel sbrinz pannacotta raita casein kasein vanilleeis speiseeis"
            " erdbeereis softeis schoko kuvertuere nutella nougat pralin"
            " scheiblette fruchtzwerg baileys croissant brioche flammkuchen quiche tiramisu"
            " carbonara alfredo tiefkuehlpizza calzone"
            " tsatsiki tsatziki tzaziki dzadziki dzaziki cacik bresso exquisa almette miree"
            " geramont"
            " montasio caciocavallo cotija kashkaval stracchino robiola provola cabrales bergader"
            " emmentaller cannoli cheesecake ziegenrolle milka toffee toffifee kinderriegel hanuta"
            " knoblauchbaguette kraeuterbaguette knoblauchbrot griessbrei hefezopf"
            " kaffeeweisser proteinpulver eiweisspulver ranchdressing pancake pfannkuchen crepe"
            " steinofenpizza schlagobers karamellso karamellsa karamellbonbon karamellcreme"
            " milkshake eiskaffee windbeutel cheeseburger",
            start="topfen ghee",
            end="lassi pudding kuchen torte muffin muffins gratin waffel waffeln brie"
            " cheese pizza pizzen",
            word="grana comte cream milk obers harzer esrom vla kiri munster eis magertopfen"
            " icecream",
        ),
        other=_any(
            "laktosefrei milchfrei milchreis milchsaeure milchsauer milchig milchlamm milchkalb"
            " erdnussbutter mandelbutter cashewbutter kakaobutter sheabutter haselnussbutter"
            " walnussbutter sesambutter apfelbutter butterbohne butternut butternuss butterpilz"
            " butterruebe buttersalat butterfisch butterzart butterweich butterdose butterpapier"
            " butterbrotpapier leberkaese fleischkaese kaeseersatz kaesereibe rahmen umrahm"
            " sahnesteif sahnefest wasserkefir puddingpulver lebkuchen reibekuchen reiskuchen"
            " schokominze eiswaffel crepepfanne",
            r"(?:reis|mais|linsen|kichererbsen|quinoa)waffeln?",
            r"\w*(?:milch|butter|sahne|joghurt|kaese)(?:ersatz|alternativen?)$",
        ),
        free=_any("", *_PLANT_MILK, r"(?:zart|edel|halb)?bitter(?:schoko|kuvertuere)"),
        phrases=(
            "creme fraiche",
            "creme double",
            "creme legere",
            "creme fine",
            "saint agur",
            "tete de moine",
            "panna cotta",
            "dulce de leche",
            "cordon bleu",
            "mousse au chocolat",
            "creme brulee",
            "caesar dressing",
            "ranch dressing",
            "saint albray",
            "bavaria blu",
            "fol epi",
            "old amsterdam",
            "queso fresco",
        ),
    ),
    "ei": _Table(
        _words(
            part="eigelb eiklar dotter eiweiss eischnee huehnerei wachtelei"
            " entenei gaenseei straussenei freilandei bioeier landeier frischeier bauernei osterei"
            " soleier fluessigei miracel schaumkuss schaumkuess schokokuss schokokuess dickmann"
            " spiegelei ruehrei trockenei omelett frittata eierlikoer mayo majon"
            " remoulade aioli hollandaise bearnaise coleslaw cocktailso cocktailsau"
            " burgerso burgersau tatarsau tatarso tartarso tartarsau joppieso joppiesau salatcreme sandwichcreme"
            " farmersalat krabbensalat spaetzle knoepfle baiser meringue biskuit"
            " kaiserschmarr pfannkuchen palatschinke crepe tortellini maultasche makrone macaron"
            " amaretti amarettini brioche quiche tiramisu zabaione zabaglione semmelknoedel"
            " serviettenknoedel schupfnudel frikadelle bulette cantuccini carbonara fleischsalat"
            " tortenboden windbeutel eclair flaedle tamago panettone knoedel kloss kloess"
            " boulette fleischkuechle fleischpflanzerl bratklops koettbullar kottbullar pancake"
            " eischwerteig ruehrteig waffelteig hefezopf challah donut doughnut quarkbaellchen"
            " gugelhupf guglhupf",
            start="eier uovo vollei eimasse eimischung",
            end="kuchen torte muffin muffins waffel waffeln eier eiern majo",
            word="ei egg eggs bioei landei frischei fruehstuecksei bratei solei berliner blini"
            " blinis",
        ),
        other=_any(
            "eifrei eierschwamm eierpflaume eierfrucht eierfruecht eiertomate eieruhr"
            " eierloeffel eierkocher eierschneider eierkarton eierersatz eiersatz mayoran"
            " leindotter"
            " huehnereigross eierfoermig knoedelbrot lebkuchen reiskuchen reibekuchen flammkuchen"
            " eiswaffel",
            r"kartoffel(?:knoedel|kloss|kloess)",
            r"(?:huehner|wachtel|enten|gaense)eintopf",
            # "zur Feier", "Schleier", "glutenfreier" – not "Senfeier", "Spiegeleier"
            r"(?:^g|schl|(?<!sen)(?<!ho)f|fr|dr|zw)eiern?$",
            r"(?:reis|mais|linsen|kichererbsen|quinoa)waffeln?",
            r"(?:kleber|weizen|soja|erbsen|molken|milch|pflanzen|reis|hanf|lupinen)eiweiss",
            r"eiweiss(?:reich|haltig|arm|brot)",
        ),
        phrases=(
            "caesar dressing",
            "sauce tartare",
            "mousse au chocolat",
            "creme brulee",
            "lemon curd",
            "tortilla de patatas",
        ),
    ),
    "nuesse": _Table(
        _words(
            part="mandel haselnuss haselnuess walnuss walnuess cashew pistazie pekan pecan"
            " macadamia paranuss nuss nuess marzipan persipan nougat krokant dukkah duqqa nutella"
            " amaretti amarettini amaretto frangipan gianduja pralin studentenfutter baklava"
            " zimtstern vanillekipferl dominostein pesto cantuccini bethmaennchen lebkuchen"
            " bienenstich florentiner stollen makrone macaron romesco muhammara korma orgeat"
            " waldorfsalat hanuta toffifee trailmix printen raffaello giotto",
            start="almond hazelnut walnut",
            word="nut nuts dukka duplo",
        ),
        other=_any(
            "genuss genuess muskatnuss muskatnuess kokosnuss kokosnuess erdnuss erdnuess"
            " nussschinken"
            " butternuss erdmandel tigernuss kolanuss nussknacker lebkuchengewuerz nussfrei"
            " kalbsnuss schweinenuss rindernuss rindsnuss kokosmakrone nuesslisalat nuesslersalat"
            " mandelgross mandelfoermig",
            # a size, a colour and a taste: "walnussgroße Kugeln", "nussig"
            r"nuss(?:gross|braun|ig|artig)",
        ),
        phrases=("linzer torte", "ajo blanco", "ferrero rocher", "kinder bueno"),
    ),
    "erdnuesse": _Table(
        _words(
            part="erdnuss erdnuess satay peanut sateso satesa satespiess gadogado padthai massaman"
            " snickers nussmischung nussmix cocktailnuess partynuess",
            word="sate flips",
        ),
        other=_any("erdnussfrei padthainudel padthaireis"),
        phrases=("gado gado", "kung pao", "pad thai"),
    ),
    "fisch": _Table(
        _FISH_ONLY,
        other=_any("tintenfisch", *_FISH_OTHER),
        free=re.compile(_FISH_FREE),
        phrases=_FISH_PHRASES,
    ),
    "krebstiere": _Table(
        _SEAFOOD, other=_any("muschelform", *_SEAFOOD_OTHER), phrases=_SEAFOOD_PHRASES
    ),
    "soja": _Table(
        _words(
            part="soja tofu edamame tempeh teriyaki hoisin shoyu tamari ponzu gochujang"
            " doenjang ketjap kecap austernso austernsau okara nutella asiaso asiasau wokso woksau"
            " soyaso soyasau oysterso oystersau kikkoman tonkatsu yakitori bulgogi ssamjang samjang okonomiyaki"
            " sukiyaki alpro",
            start="miso natto",
            end="miso",
            word="soy soya yuba inari tvp",
        ),
        other=_any("sojafrei tamarind tamarill"),
        phrases=(
            "oyster sauce",
            "asia sauce",
            "asia sosse",
            "black bean sauce",
            "schwarze bohnen sauce",
        ),
    ),
    "sellerie": _Table(
        _words(
            part="sellerie suppengruen suppengemuese suppenbund suppenwurzel suppengewuerz"
            " wurzelwerk"
            " wurzelgemuese roestgemuese eintopfgemuese waldorfsalat mirepoix soffritto suffritto"
            " kraeutersalz maggi fondor",
            word="celery aromat",
        ),
        other=_any("selleriefrei"),
    ),
    "senf": _Table(
        _words(part="senf dijon mostrich mostert piccalilli moutarde bautzner", word="mustard"),
        other=_any("senffrei"),
    ),
    "sesam": _Table(
        _words(
            part="sesam tahin hummus hummous houmous hoummous hoummus hommus gomasio gomashio"
            " dukkah"
            " duqqa zaatar halva halwa helva chalva furikake hoisin ganoush ghanoush ganusch"
            " ghanouj"
            " ganouj moutabal mutabal togarashi",
            word="humus simit dukka zatar zahtar sesame",
        ),
        other=_any("sesamfrei"),
        phrases=("za atar", "everything bagel"),
    ),
}
_TABLES: dict[str, _Table] = {
    KIND_MEAT: _Table(
        _MEAT,
        other=_any(*_MEAT_OTHER),
        free=_any("", *_MEAT_FREE),
        phrases=_MEAT_PHRASES,
    ),
    KIND_FISH: _Table(
        (*_FISH_ONLY, *_SEAFOOD),
        other=_any("muschelform", *_FISH_OTHER, *_SEAFOOD_OTHER),
        free=re.compile(_FISH_FREE),
        phrases=(*_FISH_PHRASES, *_SEAFOOD_PHRASES),
    ),
    KIND_ANIMAL: _Table(_ANIMAL, other=_any(_ANIMAL_OTHER)),
    **_ALLERGEN_TABLES,
}
# meat words that also name a cut or a shape of fish ("Lachssteak", "Fischfrikadelle")
_SHAPE_WORDS = _set(
    "steak frikadelle bulette nugget schnitzel gulasch tatar carpaccio patty patties filet"
    " filets kotelett klops keule braten roulade geschnetzelt frikassee schaschlik fleisch"
    " koefte wings carbonara"
)
# verbs that look like a food (as written: "Bröseln" is a noun)
_VERBS = frozenset({"bröseln", "brösele", "toasten", "toaste", "getoastet", "getoastete"})
# parts of a line that name no food of their own
_NO_FOOD = re.compile(
    r"\b(?:frankfurter\s+(?:grüne\w*|gruene\w*|kräuter)|nürnberger\s+(?=lebkuchen)"
    r"|wiener\s+(?=boden|böden|melange|kaffee|kipferl|mischung|(?:apfel)?strudel)"
    r"|thüringer\s+(?=majoran)|serrano[- ]?chilis?"
    r"|pasta[- ]?(?:soße|sosse|sauce)n?|toast[- ]?gewürz)\b",
    re.IGNORECASE,
)
# nobody sees them, but they split a word ("Erd\u00adnuss") – the joiner of emojis stays
INVISIBLE = re.compile(
    "[\u00ad\u200b\u200c\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]|(?<=\\w)\u200d"
)
# "dunkle Schokolade" is "Zartbitterschokolade"
_DARK = re.compile(
    r"\b(?:dunkle|bittere|halbbittere)[nr]?\s+(?=schokolade|kuvertüre)", re.IGNORECASE
)
# two written words that are one ("Hamburger Brötchen", "Hot Dog Buns", "Mais Tortillas")
_ONE_WORD = re.compile(
    r"\b(hamburger|hot[- ]?dog|döner|kebab|kebap|steakhouse|steakhaus)[- ]+"
    r"(?=br[oö]t|buns?\b|semmel|weck|fladen|pommes|frites|fries|wedges)"
    r"|\b(mais|reis|linsen|kichererbsen|tortilla)[- ]+"
    r"(?=tortilla|chips\b|nudel|pasta|penne|spaghetti|fusilli|waffel)",
    re.IGNORECASE,
)
_KRANZ = re.compile(r"\bfrankfurter\s+kranz\b", re.IGNORECASE)  # with butter cream and nuts
_KLOESSE = re.compile(r"\bthüringer\s+(?=kl[oö](?:ß|ss))", re.IGNORECASE)  # of potatoes
# "Müsli ohne Nüsse", "ohne Milch und Ei" – not "ohne Laktose und Butter"
_WITHOUT = re.compile(
    r"\bohne\s+[^\W\d_]+(?:\s+(?:und|oder)\s+(?:gluten|la[ck]tose|milch|eier|ei|nüsse|erdnüsse"
    r"|soja|sellerie|senf|sesam|fleisch|fisch|zucker|salz)\b)?",
    re.IGNORECASE,
)
# "Gehacktes" (mince), not "gehacktes Basilikum"; "den Braten", not "zum Braten"
_GEHACKTES = re.compile(
    r"\bGehackte[sm]\b(?!\s+[A-ZÄÖÜ])|\bgehacktes(?=\s*$|\s+vo[mn]\b)"
    r"|(?:(?<=\b[Dd]as )|(?<=\b[Dd]em )|(?<=\b[Vv]om )|(?<=\bzum ))Gehackten?\b(?!\s+[A-ZÄÖÜ])"
    r"|(?:(?<=\b[Dd]en )|(?<=\b[Dd]er )|(?<=\b[Ee]inen ))Braten\b"
)
# what stands between the foods of a line
_SPLIT = re.compile(r"\s+(?:oder|bzw\.?|und|&|\+)\s+|\s*[,;()/]\s*", re.IGNORECASE)

# a line that is free of it ("vegane Butter", "laktosefreie Milch", "glutenfreie Nudeln")
_PLANT_LINE = re.compile(r"(^| )(vegan\w*|(rein )?pflanzlich\w*)( |$)")
_VEG_LINE = re.compile(
    r"(^| )(vegan\w*|vegetarisch\w*|veggie\w*|fleischlos\w*|fleischfrei\w*|pflanzlich\w*)( |$)"
)
_LINE_FREE = {
    "gluten": re.compile(r"gluten ?frei|ohne gluten( |$)"),
    "laktose": re.compile(
        rf"la[ck]tose ?frei|milchfrei|ohne (la[ck]tose|milch)( |$)|{_PLANT_LINE.pattern}"
    ),
    "ei": re.compile(r"(^| )(huehner)?eifrei|ohne ei(er)?( |$)|(^| )vegan\w*( |$)"),
    "nuesse": re.compile(r"(^| )nussfrei|ohne nuesse( |$)"),
    "erdnuesse": re.compile(r"erdnussfrei|ohne erdnuesse( |$)"),
    "fisch": re.compile(rf"(^| )fischfrei|{_VEG_LINE.pattern}"),
    "krebstiere": _VEG_LINE,
    "soja": re.compile(r"sojafrei|ohne soja( |$)"),
    "sellerie": re.compile(r"selleriefrei|ohne sellerie( |$)"),
    "senf": re.compile(r"senffrei|ohne senf( |$)"),
    "sesam": re.compile(r"sesamfrei|ohne sesam( |$)"),
}
# pasta of something else than wheat, soy sauce without it – the words these can stand for
_OTHER_GRAIN = re.compile(
    r"(^| )(tamari|aus (rote[nr]? |gelbe[nr]? )?"
    r"(linsen|kichererbsen|reis|mais|erbsen|bohnen|sojabohnen|edamame)(mehl)?)( |$)"
)
_OTHER_GRAIN_WORDS = _set(
    "nudel pasta spaghett penne fusilli farfalle tagliatelle makkaroni rigatoni linguin spirelli"
    " vermicelli couscous sojaso sojasau soyaso soyasau"
) | {"soja sauce", "soja sosse"}
# words that say that a food is free of something, and what may stand next to them
_SAYS = (
    r"vegan\w{0,2}|vegetarisch\w{0,2}|veggie|pflanzlich\w{0,2}|fleischlos\w{0,2}"
    r"|(?:gluten|la[ck]tose|milch|ei|nuss|erdnuss|soja|sellerie|senf|sesam|fisch|fleisch)"
    r" ?frei\w{0,2}"
    r"|ohne (?:gluten|la[ck]tose|milch|ei|nuesse|erdnuesse|soja|sellerie|senf|sesam)"
)
_STATEMENT = re.compile(
    rf"(?:(?:100|bio|tk|rein|natuerlich|von natur aus|immer|unbedingt|garantiert) )*"
    rf"(?:{_SAYS}|{_OTHER_GRAIN.pattern})(?: zertifiziert\w*| {_SAYS})*"
)
# "nicht vegan", "für die vegane Version": the food itself is not
_NOT_SAID = re.compile(
    rf"(?:^|(?<= ))(?:(?:nicht|kein\w*|nie)(?: \w+)?|fuer(?: \w+){{0,2}}) (?:{_SAYS})(?= |$)"
)
# "vegan möglich", "vegetarisch weglassen", "laktosefrei geht auch": somebody has the choice
_CHOICE = (
    r"moeglich|machbar|ersetz\w*|austausch\w*|weglass\w*|weg|geht|gehen|klappt|variante\w*"
    r"|version\w*|statt|oder|evtl|eventuell|ggf|wahlweise|alternativ|optional|lieber|besser"
    r"|auch|gerne?|wenn|falls|bei|moeglichst|idealerweise|wer mag|tipp"
    r"|nach (?:wunsch|wahl|belieben)"
)
_OPEN = re.compile(rf"(^| )({_CHOICE})( |$)")
_DENIES = re.compile(r"(^| )(nicht|kein\w*|nie)( |$)")

# plant foods that no category knows ("Tofu", "Topinambur")
_PLANT_FOODS = _words(
    part="tofu tempeh seitan jackfruit sojaschnetzel artischocke okra chicoree radicchio endivie"
    " kresse estragon kerbel liebstoeckel sauerampfer melisse galgant kardamom piment vanille"
    " sumach bockshornklee kokos haferdrink sojadrink mandeldrink reisdrink schwarzwurzel"
    " topinambur feige pflaume zwetschge mirabelle aprikose papaya passionsfrucht maracuja"
    " litschi physalis quitte grapefruit pomelo cranberr harissa maronen kastanie bambus tapioka"
    # what is in these says only their label: see unknown_diet() of ai_recipes.py
    " bruehe bouillon fond bratensosse bratensauce"
    " maniok steckruebe ruebchen rettich daikon wasabi amaranth buchweizen flohsamen hanfsamen"
    " stevia xylit erythrit lupine rotkraut blaukraut cornichon ajvar clementine kumquat rauke"
    " portulak postelein loewenzahn brennnessel holunder pflaumenmus fruchtaufstrich aquafaba"
    " shiitake morchel enoki judasohr sprossen shirataki konjak suppengruen letscho wakame"
    " kaiserschote stielmus romanesco drillinge aronia batavia pflanzenfett frittierfett bratfett"
    " trueffel beifuss wacholder berberitze baharat tandoori pommes kartoffelecken wedges"
    " roestzwiebel lorbeer eiswuerfel kaki hefeflocken margarine speisestaerke falafel bratling"
    " yuzu matcha pektin nigella chipotle enchilada sago arborio carnaroli kresse krautsalat"
    " antipasti bohnenkraut hokkaido butternut batate pimenton preiselbeer blutorange beluga puy"
    " pinto cannellini mungo mung eisberg seitling frites hirschhornsalz sushireis cranberries"
    " habanero kaffir baerlauch szechuan sharonfrucht tonkabohne lebensmittelfarbe weinbrand"
    " granatapfel backaroma leindotter marsala sherry portwein fluessigrauch masala kalamata adobo"
    " kraut beere kirsche tamarind",
    start="algen nori kombu miso mohn teff",
    word="ruebe rueben anis agar mirin rum cognac likoer wodka gin acai romana gelee ysop",
)
_PLANT_PHRASES = (
    "ras el hanout",
    "garam masala",
    "mu err",
    "kala namak",
    "mixed pickles",
    "refried beans",
    "corn ribs",
    "taco shells",
    "pul biber",
    "flower sprouts",
    "rote gruetze",
    "lollo rosso",
    "aceto balsamico",
    "chili sin carne",
    "baba ghanoush",
    "baba ganoush",
    "baba ganusch",
    "sour cream",
    "sambal oelek",
    "mole poblano",
    "herbes de provence",
    "taco schalen",
    "wan tan blaetter",
    "eau de vie",
)
# what a food is cut, packed, sorted or cooked into: no food of its own ("Speckwürfel",
# "Babymais", "Käsesoße")
_FOOD_FORMS = _set(
    "wuerfel scheibe streifen stueck stuecke stuecken ring roeschen spalte stift raspel flocke"
    " blatt blaetter kern korn koerner same mark pulver granulat paste mus schale abrieb saft"
    " zeste zehe knolle kopf stange herz halme mix mischung schote gras creme brei pueree stampf"
    " sosse sauce suppe schaum chip baellchen taler ersatz alternative"
    " mini baby bio jung natur schnitt block rolle kugel perl perle brat back bratlings wok"
    " pfannen suppen koch grill reib reibe streu tafel speise haus misch rauch raeucher rot"
    " rosen weiss schwarz gruen gelb braun bunt suess sauer wild feld garten winter sommer busch"
    " staude china spitz palm kaiser mai silber seiden huetten bauern land berg alm hirten"
    " ziegen schaf schafs bueffel frucht einlege sonnenblumen salz gewuerz steakhouse"
    " mehrkorn vollkorn asia party cocktail papier trocken bluete wurzel aroma extrakt schmelz"
    " schmelze hart weich lang rund band spiral teller meer knusper blaettchen abschnitt ofen"
    " kolben fruechte beer brom stachel johannis goji eich pflueck fruehling bleich augen lima ess"
    " sau schrot nibs thai steif sweet pfanne kapuziner fuenf saison kirsch schael spiegel ruehr"
    " oster rinde"
)
# words of an ingredient that say nothing about what it is
_FOOD_NOTES = _set(
    "groesse gr typ type klasse art sorte packung pck dose glas becher beutel tuete flasche stk"
    " stueck fett kuehlregal kuehltheke geschmack bedarf vortag markt extra vergine nativ natives"
    " natur light vegan vegane veganer veganes veganen vegetarisch vegetarische vegetarischer"
    " vegetarisches veggie xl xxl fuer mit und aus vom von zum zur nach"
)
# what a food is for or where it comes from: "Butter zum Braten", "Brot vom Vortag"
_FOR_WHAT = re.compile(r"\s(?:zum|zur|für|nach|vom|je|à|ca\.?)\s.*$", re.IGNORECASE)

# --------------------------------------------------------------------------------------
# Devices: words in the steps (folded) and the tags that need one
# --------------------------------------------------------------------------------------
_DEVICE_PATTERNS: dict[str, re.Pattern[str]] = {
    DEVICE_OVEN: re.compile(
        r"(^| )(back)?ofen( |$)|backofen|umluft|unterhitze|backblech|auflaufform"
        r"|(^| )(im|in den|aus dem) ofen( |$)"
    ),
    DEVICE_MICROWAVE: re.compile(r"mikrowelle"),
    DEVICE_AIRFRYER: re.compile(r"heissluftfritteuse|heissluft fritteuse|airfryer|air fryer"),
    DEVICE_GRILL: re.compile(r"(^| )grill( |$)|grillrost|(^| )grillen( |$)|holzkohle|gasgrill"),
    DEVICE_MIXER: re.compile(r"thermomix|kuechenmaschine|monsieur cuisine|varoma"),
    DEVICE_PRESSURE: re.compile(r"schnellkochtopf|dampfdrucktopf|instant ?pot|druckgarer"),
    DEVICE_SLOW: re.compile(r"slow ?cooker|schongarer|crock ?pot"),
    DEVICE_RACLETTE: re.compile(r"raclette ?(geraet|grill|pfaenn)|pfaennchen"),
    DEVICE_FONDUE: re.compile(r"fonduetopf|fondue ?(topf|gabel|set)|rechaud"),
    DEVICE_WAFFLE: re.compile(r"waffeleisen"),
    DEVICE_STOVE: re.compile(
        r"pfanne|(^| )(koch)?topf|(^| )wok( |$)|(^| )herd( |$)|kasserolle"
        r"|koecheln|aufkochen|anbraten|anduensten|duensten|blanchier|(^| )(braten|kochen)( |$)"
    ),
}
# "Grillpfanne", "Backofengrill", "Grillschale" (on a grill: keeps the grill), "Grillgewürz"
_GRILL_NOT = re.compile(r"grillpfanne|backofengrill|ofengrill|grillgewuerz|grillsosse|grillsauce")
_ALT = re.compile(r"(^| )oder( |$)")
_TAG_DEVICES = {
    "ofen": DEVICE_OVEN,
    "backen": DEVICE_OVEN,
    "auflauf": DEVICE_OVEN,
    "pizza": DEVICE_OVEN,
    "kuchen": DEVICE_OVEN,
    "fondue": DEVICE_FONDUE,
    "raclette": DEVICE_RACLETTE,
    "heissluftfritteuse": DEVICE_AIRFRYER,
    "airfryer": DEVICE_AIRFRYER,
    "thermomix": DEVICE_MIXER,
    "slowcooker": DEVICE_SLOW,
}

# --------------------------------------------------------------------------------------
# Cuisines (by tag) and flavours (tags, name, ingredients)
# --------------------------------------------------------------------------------------
_CUISINE_TAGS = {
    "deutsch": (
        "deutsch",
        "hausmannskost",
        "schwaebisch",
        "bayerisch",
        "fraenkisch",
        "norddeutsch",
        "rheinisch",
        "oesterreichisch",
        "schweizerisch",
    ),
    "italienisch": ("italienisch", "pizza"),
    "asiatisch": (
        "asiatisch",
        "thailaendisch",
        "chinesisch",
        "japanisch",
        "vietnamesisch",
        "koreanisch",
        "indonesisch",
    ),
    "mexikanisch": ("mexikanisch", "tex mex", "texmex"),
    "griechisch": ("griechisch",),
    "indisch": ("indisch",),
    "orientalisch": (
        "orientalisch",
        "tuerkisch",
        "arabisch",
        "libanesisch",
        "marokkanisch",
        "persisch",
    ),
    "franzoesisch": ("franzoesisch",),
    "amerikanisch": ("amerikanisch",),
    "spanisch": ("spanisch", "tapas"),
}
_NOT_ITALIAN = re.compile(r"mac and cheese|mac n cheese|nudelsalat|kaesespaetzle|spaetzle")
_FLAVOR_WORDS = {
    "scharf": (
        "chili",
        "jalapeno",
        "sriracha",
        "sambal",
        "cayenne",
        "harissa",
        "tabasco",
        "pfefferschote",
        "peperoncini",
        "currypaste",
        "gochujang",
        "wasabi",
    ),
    "wuerzig": (
        "curry",
        "kreuzkuemmel",
        "kurkuma",
        "garam masala",
        "ras el hanout",
        "zimt",
        "ingwer",
        "piment",
        "koriander",
        "rauchpaprika",
        "geraeuchert",
        "chili",
    ),
    "frisch": (
        "salat",
        "zitrone",
        "limette",
        "gurke",
        "rucola",
        "minze",
        "basilikum",
        "dill",
        "petersilie",
        "koriander",
        "schnittlauch",
        "kraeuter",
        "tomate",
    ),
    "deftig": (
        "speck",
        "bacon",
        "bratwurst",
        "wurst",
        "sauerkraut",
        "schweinebauch",
        "eisbein",
        "kassler",
        "kasseler",
        "leberkaese",
        "knoedel",
        "schmalz",
        "haxe",
    ),
    "cremig": (
        "sahne",
        "rahm",
        "schmand",
        "creme fraiche",
        "mascarpone",
        "frischkaese",
        "kaesesosse",
        "kaesesauce",
        "hollandaise",
        "kokosmilch",
        "cremefine",
    ),
    "herzhaft": (
        "kaese",
        "speck",
        "schinken",
        "zwiebel",
        "hack",
        "wurst",
        "parmesan",
        "bergkaese",
    ),
}
_FLAVOR_TAGS = {
    "scharf": ("scharf",),
    "wuerzig": ("curry", "indisch", "orientalisch", "mexikanisch", "thailaendisch"),
    "frisch": ("salat", "sommer", "bowl"),
    "deftig": ("eintopf", "braten", "schwaebisch", "bayerisch", "hausmannskost"),
    "cremig": ("cremig",),
    "suess": ("suess", "dessert", "kuchen"),
    "mild": ("mild", "kinder"),
    "herzhaft": ("herzhaft", "auflauf", "eintopf", "braten", "pfanne"),
}
_FLAVOR_NAME = {
    "scharf": ("scharf", "chili", "diavolo", "arrabbiata", "vindaloo"),
    "cremig": ("cremig", "rahm", "sahne", "carbonara", "alfredo", "creme"),
    "frisch": ("salat", "bowl", "sommer"),
    "suess": ("suess", "dessert", "pudding", "muffin", "waffel", "pfannkuchen", "kaiserschmarrn"),
    "deftig": ("deftig", "eintopf", "braten", "haxe", "kraut"),
}
READY_MEAL_TAG = "fertiggericht"


# --------------------------------------------------------------------------------------
# The analysis of a recipe (cached)
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class RecipeInfo:
    """What the rules know about a recipe."""

    diet: str
    allergens: frozenset[str]
    devices: tuple[frozenset[str], ...]  # groups of alternatives, each one is needed
    cuisines: frozenset[str]
    flavors: frozenset[str]
    minutes: int | None


_CACHE: dict[tuple[Any, ...], RecipeInfo] = {}
_CACHE_MAX = 4096


def _raw_lines(recipe: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(name, note) of the ingredients (a line of text: the whole line as the name)."""
    result = []
    for item in recipe.get("ingredients") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
            if name:
                result.append((name, str(item.get("note") or "")))
        elif isinstance(item, str) and item.strip():
            result.append((item, ""))
    return result


def _signature(recipe: Mapping[str, Any]) -> tuple[Any, ...]:
    return (
        recipe.get("id"),
        str(recipe.get("name") or ""),
        tuple(str(t) for t in recipe.get("tags") or []),
        tuple(_raw_lines(recipe)),
        tuple(str(s) for s in recipe.get("steps") or []),
        recipe.get("total_time"),
        recipe.get("prep_time"),
        recipe.get("cook_time"),
    )


def recipe_info(recipe: Mapping[str, Any]) -> RecipeInfo:
    """The analysis of a recipe (diet, allergens, devices, cuisines, flavours, minutes)."""
    key = _signature(recipe)
    if (cached := _CACHE.get(key)) is not None:
        return cached
    tags = {fold(str(t)) for t in recipe.get("tags") or []}
    raw = _raw_lines(recipe)
    # the names and the notes ("z. B. Gouda") are lines of their own
    lines = [fold(n) for n, _ in raw] + [fold(note) for _, note in raw if note]
    steps = [fold(str(s)) for s in recipe.get("steps") or []]
    name = fold(str(recipe.get("name") or ""))
    allergens = _allergens(raw)
    info = RecipeInfo(
        diet=_diet(tags, raw, allergens),
        allergens=frozenset(allergens),
        devices=_devices(tags, steps, name),
        cuisines=frozenset(_cuisines(tags, name)),
        flavors=frozenset(_flavors(tags, lines, name)),
        minutes=recipe_minutes(recipe),
    )
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.clear()
    _CACHE[key] = info
    return info


def recipe_minutes(recipe: Mapping[str, Any]) -> int | None:
    """The total time of a recipe in minutes (prep + cook when there is no total), None
    when unknown."""
    try:
        total = int(recipe.get("total_time") or 0)
    except (TypeError, ValueError):
        total = 0
    if total > 0:
        return total
    total = 0
    for key in ("prep_time", "cook_time"):
        try:
            total += max(0, int(recipe.get(key) or 0))
        except (TypeError, ValueError):
            continue
    return total or None


def _match(token: str, word: str, mode: str) -> bool:
    if mode == "word":
        return token == word
    if mode == "start":
        return token.startswith(word)
    if mode == "end":
        return token.endswith(word)
    return word in token


# a written word with its hyphens ("Reis-Nudeln", "Za'atar")
_RAW_WORD = re.compile(r"[^\W_]+(?:[-\u2010\u2011'’][^\W_]+)*")
Hit = tuple[str, str]  # (kind, word of its table)


def _spans(pattern: re.Pattern[str] | None, text: str) -> list[tuple[int, int]]:
    return [m.span() for m in pattern.finditer(text)] if pattern is not None else []


@lru_cache(maxsize=16384)
def _word_hits(raw: str) -> tuple[frozenset[Hit], frozenset[Hit], frozenset[str]]:
    """What a written word contains, what it is free of although it is named like it
    ("Reisnudeln": gluten, "nudel") and the kinds it only looks like ("Muskatnuss": nuesse).
    A hyphenated word counts as a whole and by its parts."""
    if raw in _VERBS:
        return frozenset(), frozenset(), frozenset()
    text = ""
    starts, ends = set(), set()
    for part in fold(raw).split():
        starts.add(len(text))
        text += part
        ends.add(len(text))
    has: set[Hit] = set()
    free: set[Hit] = set()
    other: set[str] = set()
    for kind, table in _TABLES.items():
        spans: tuple[list[tuple[int, int]], list[tuple[int, int]]] | None = None
        for word, mode in table.words:
            at = text.find(word)
            while at >= 0:
                end = at + len(word)
                if (mode in ("part", "end") or at in starts) and (
                    mode in ("part", "start") or end in ends
                ):
                    if spans is None:
                        spans = _spans(table.other, text), _spans(table.free, text)
                    if any(a < end and at < b for a, b in spans[0]):
                        other.add(kind)
                    elif any(a < end and at < b for a, b in spans[1]):
                        free.add((kind, word))
                    else:
                        has.add((kind, word))
                at = text.find(word, at + 1)
    return frozenset(has), frozenset(free - has), frozenset(other)


@dataclass(frozen=True)
class _Line:
    """What an ingredient line contains and is free of, see _word_hits()."""

    has: frozenset[Hit] = frozenset()
    free: frozenset[Hit] = frozenset()
    other: frozenset[str] = frozenset()

    def kinds(self) -> set[str]:
        return {kind for kind, _ in self.has}

    def words(self, kind: str) -> set[str]:
        return {word for k, word in self.has if k == kind}


def _free_kinds(folded: str) -> set[str]:
    """The kinds a text says the food is free of ("vegan", "glutenfrei") – nothing when it
    says that it is not or leaves the choice ("nicht vegan", "vegan möglich")."""
    folded = _NOT_SAID.sub(" ", folded)
    if _OPEN.search(folded):
        return set()
    free = {kind for kind, pattern in _LINE_FREE.items() if pattern.search(folded)}
    if _VEG_LINE.search(folded):
        free |= {KIND_MEAT, KIND_FISH}
    if _PLANT_LINE.search(folded):
        free |= {KIND_ANIMAL}
    return free


# plant-based meat is mostly soy and wheat, the vegetarian one often egg white
_MEATLIKE_NOT = re.compile(
    r"bruehe|fond|bouillon|gelatine|goetterspeise|gumm|marshmallow|pudding|schmalz|aspik|braten"
)
_SOY_FREE_MEAT = re.compile(r"erbsen|lupine|pilz|jackfruit|linsen|gemuese|sonnenblume")
_EGG_MEAT = _set(
    "wurst wuerst schnitzel nugget frikadelle bulette boulette aufschnitt salami schinken lyoner"
    " wiener mortadella"
)
_SUBSTITUTE = re.compile(
    r"(fleisch|fisch|haehnchen|huehnchen|hack|wurst|speck|schinken)\w*(ersatz|alternative)"
)


def _tidy(text: str) -> str:
    """A written text the way the rules read it: no invisible characters, one spelling."""
    text = INVISIBLE.sub("", unicodedata.normalize("NFC", text))
    text = text.replace("œ", "oe").replace("Œ", "Oe").replace("æ", "ae").replace("Æ", "Ae")
    text = _KLOESSE.sub("Kartoffel-", _KRANZ.sub("Krokant-Torte", text))
    text = _DARK.sub("Zartbitter-", _NO_FOOD.sub(" ", text))
    return _ONE_WORD.sub(lambda m: re.sub(r"[- ]", "", m.group()) + "-", text)


def _freed(line: _Line, folded: str, said: str | None = None) -> _Line:
    """A line without what the text says it is free of. said: where it says so (a note), when
    that is not the text itself."""
    gone = _free_kinds(folded if said is None else said)
    lost = {hit for hit in line.has if hit[0] in gone}
    if _OTHER_GRAIN.search(folded if said is None else said):
        lost |= {("gluten", word) for word in _OTHER_GRAIN_WORDS} & line.has
    has = line.has - lost
    if (words := {w for kind, w in lost if kind == "laktose"}) and not (
        KIND_ANIMAL in gone or "milchfrei" in folded
    ):
        has |= {(KIND_ANIMAL, w) for w in words}  # "laktosefreie Milch" is still milk
    if KIND_MEAT in gone:
        if KIND_ANIMAL not in gone:
            has |= {(KIND_ANIMAL, "vegetarisch")}  # "vegetarische Wurst": not vegan
        meat = {w for kind, w in lost if kind in (KIND_MEAT, KIND_FISH)}
        if (meat or "burger" in folded) and not _MEATLIKE_NOT.search(folded):
            if "soja" not in gone and not _SOY_FREE_MEAT.search(folded):
                has |= {("soja", "fleischersatz")}
            if "gluten" not in gone and any(kind == KIND_MEAT for kind, _ in lost):
                has |= {("gluten", "fleischersatz")}
            if "ei" not in gone and meat & _EGG_MEAT:
                has |= {("ei", "fleischersatz")}
    return _Line(has, line.free | lost, line.other) if has != line.has else line


def _part_line(text: str) -> _Line:
    folded = fold(text.replace("?", " eventuell "))
    text = _WITHOUT.sub(" ", text)
    has: set[Hit] = set()
    free: set[Hit] = set()
    other: set[str] = set()
    for raw in _RAW_WORD.findall(text):
        for found, more in zip((has, free, other), _word_hits(raw), strict=True):
            found |= more  # type: ignore[operator]
    padded = f" {fold(text)} "
    has |= {
        (kind, phrase)
        for kind, table in _TABLES.items()
        for phrase in table.phrases
        if f" {phrase} " in padded
    }
    if _GEHACKTES.search(text):
        has.add((KIND_MEAT, "hack"))
    if _SPICE_LINE.search(folded):
        has = {hit for hit in has if hit[0] not in (KIND_MEAT, KIND_FISH)}
        other.add(KIND_MEAT)
    if _SUBSTITUTE.search(folded.replace(" ", "")):
        has |= {
            (KIND_ANIMAL, "vegetarisch"),
            ("soja", "fleischersatz"),
            ("gluten", "fleischersatz"),
        }
    return _freed(_Line(frozenset(has), frozenset(free - has), frozenset(other)), folded)


# "1 kg Braten", "kalter Braten": the roast, not "zum Braten"
_ROAST = re.compile(r"(?:(?:kalter|kalten|saftiger|magerer) )?braten")
# "Brühe (Rind)": what it is made of
_BROTH = re.compile(r"(?:bruehe|bouillon|fond)$")
# "Gyros Gewürzmischung", not "Hähnchen mit Gewürzmischung"
_SPICE_LINE = re.compile(r"^(?!.* (mit|in) ).*(gewuerz(?!t)\w*|wuerzmischung|wuerzer|wuerzsalz)$")


def _parts(text: str) -> list[str]:
    """The foods of a line and what stands next to them ("Butter (vegan)", "Speck oder
    Tofu"); "ohne Milch und Ei" stays together."""
    text = _WITHOUT.sub(lambda m: re.sub(r"\s+(?:und|oder)\s+", "+ohne ", m.group()), text)
    return [part for part in _SPLIT.split(text) if part and part.strip()]


def _joined_lines(parts: Iterable[_Line]) -> _Line:
    lines = list(parts)
    if len(lines) == 1:
        return lines[0]
    return _Line(
        frozenset().union(*(p.has for p in lines)),
        frozenset().union(*(p.free for p in lines)),
        frozenset().union(*(p.other for p in lines)),
    )


@lru_cache(maxsize=8192)
def _line(text: str) -> _Line:
    """The analysis of a line of text. Every food of it counts on its own ("Butter oder
    Margarine"); a part that only says "vegan" belongs to the one before."""
    lines: list[tuple[_Line, str]] = []
    for part in _parts(_tidy(text)):
        folded = fold(part)
        if lines and "?" not in part and _STATEMENT.fullmatch(folded):
            line, name = lines[-1]
            lines[-1] = _freed(line, f"{name} {folded}", folded), name
        else:
            lines.append((_part_line(part), folded))
    return _joined_lines(line for line, _ in lines)


def _said(note: str, link: str = " ") -> str:
    """What a note says for sure about its ingredient ("glutenfrei", "vegan"), folded – not
    "vegan: Margarine", "nicht vegan" or "laktosefrei geht auch"."""
    if not note or "?" in note or _OPEN.search(fold(note)):
        return ""
    parts = (fold(part) for part in _parts(_tidy(note)) if ":" not in part)
    return link.join(part for part in parts if _STATEMENT.fullmatch(part))


@lru_cache(maxsize=8192)
def _ingredient(name: str, note: str = "") -> _Line:
    """The analysis of an ingredient. A note can say that it is free of something ("Nudeln
    (glutenfrei)"), unless it leaves the choice open; what else it names is not part of it."""
    line = _line(name)
    if not note:
        return line
    if said := _said(note, ", "):
        line = _line(f"{name}, {said}")  # of "Speck oder Tofu (vegan)" only the tofu
    dark = re.search(r"(^| )(zart|edel|halb)?bitter( |$)|(^| )dunkel", fold(note))
    if dark and (lost := line.has & {("laktose", "schoko"), ("laktose", "kuvertuere")}):
        line = _Line(line.has - lost, line.free | lost, line.other)
    return line


def _diet(tags: set[str], raw: list[tuple[str, str]], allergens: set[str]) -> str:
    if "vegan" in tags:
        return RECIPE_VEGAN
    if "vegetarisch" in tags:
        return RECIPE_VEGGIE
    meat = fish = animal = False
    for name, note in raw:
        line = _ingredient(name, note)
        if fold(note).startswith("mit "):  # "Kartoffelsalat (mit Speck)"
            line = _joined_lines((line, _line(note)))
        elif note and _BROTH.search(fold(name)):
            line = _joined_lines((line, _line(sure_note(note))))
        if _ROAST.fullmatch(fold(_tidy(name))):
            meat = True
        if words := line.words(KIND_FISH):
            fish = True
        if line.words(KIND_MEAT) - (_SHAPE_WORDS if words else frozenset()) or (
            not words
            and KIND_MEAT not in line.other
            and KIND_FISH not in line.other
            and not {KIND_MEAT, KIND_FISH} & {kind for kind, _ in line.free}
            and KIND_MEAT not in _free_kinds(f"{fold(name)} {_said(note)}")
            and guess_category(_tidy(name)) == "Fleisch & Fisch"
            and not _food_name(name)  # "Tamarinde" is no "Rind"
        ):
            meat = True
        if line.words(KIND_ANIMAL):
            animal = True
    if meat:
        return RECIPE_MEAT
    if fish:
        return RECIPE_FISH
    if READY_MEAL_TAG in tags:
        # a ready meal without a "vegetarisch" tag: its filling is not known (canned
        # ravioli, a frozen Bami Goreng) – not vegetarian
        return RECIPE_MEAT
    if not raw or animal or allergens & {"laktose", "ei"}:
        # no ingredients: not known – vegetarian, never vegan
        return RECIPE_VEGGIE
    return RECIPE_VEGAN


def _allergens(raw: list[tuple[str, str]]) -> set[str]:
    """The allergens of (name, note) – what a note names ("z. B. Gouda") counts, too."""
    found: set[str] = set()
    for name, note in raw:
        found |= _ingredient(name, note).kinds()
        if note:
            found |= _line(note).kinds()
    return found & _ALLERGEN_TABLES.keys()


def table_words() -> frozenset[str]:
    """Every whole food word of the tables (at least 4 letters)."""
    tables = (words for table in _TABLES.values() for words in (table.words,))
    return frozenset(w for words in (*tables, _PLANT_FOODS) for w, _mode in words if len(w) >= 4)


def said_of(name: str, note: str = "") -> str:
    """The (folded) name of an ingredient with what the rest of it and its note say for
    sure: "Brühe (vegan)", not "Brühe (vegan: Gemüsebrühe)"."""
    first, *more = _parts(_tidy(name)) or [""]
    return " ".join(filter(None, (fold(first), _said(", ".join(more)), _said(note))))


def free_of(name: str, note: str = "") -> set[str]:
    """The allergens a text says it is free of ("vegane Currypaste": also laktose, fisch)."""
    return _free_kinds(said_of(name, note)) & _ALLERGEN_TABLES.keys()


def says_diet(name: str, note: str = "") -> str:
    """The diet an ingredient says it is made for ("pflanzliche Margarine": vegan), or ""."""
    free = _free_kinds(said_of(name, note))
    if KIND_ANIMAL in free:
        return RECIPE_VEGAN
    return RECIPE_VEGGIE if KIND_MEAT in free else ""


def sure_note(note: str) -> str:
    """A (folded) note that names what the ingredient is ("mit Spinat") – "" when it leaves
    a choice or says what it is not."""
    folded = fold(note)
    if ":" in note or "?" in note or _OPEN.search(folded) or _DENIES.search(folded):
        return ""
    return folded


def text_allergens(text: str) -> set[str]:
    """The allergens a text names ("Cashewkerne", "Muscheln")."""
    return _line(text).kinds() & _ALLERGEN_TABLES.keys()


def made_of(word: str, vocabulary: frozenset[str], needed: frozenset[str] | None = None) -> bool:
    """Is a (folded) word made of nothing but words of the vocabulary ("nudelsalat"), with
    the letters German puts between them ("n", "s") and its endings? needed: one of the
    words has to be one of these."""

    failed: set[tuple[int, bool, bool]] = set()

    def rest_of(rest: str, first: bool, found: bool) -> bool:
        if not rest or (not first and rest in ("n", "en", "e", "s", "es", "chen")):
            return found and not first
        if (state := (len(rest), first, found)) in failed:
            return False
        for end in range(len(rest), 1, -1):
            part = rest[:end]
            if part not in vocabulary or (end == 2 and len(word) > 2):
                continue
            tail, there = rest[end:], found or needed is None or part in needed
            if rest_of(tail, False, there) or any(
                tail.startswith(link) and rest_of(tail[len(link) :], False, there)
                for link in ("n", "en", "e", "s", "es")
                if tail != link
            ):
                return True
        failed.add(state)
        return False

    return rest_of(word, True, False)


def _single(words: Iterable[str]) -> frozenset[str]:
    return frozenset(w for w in words if " " not in w and (len(w) >= 3 or w == "ei"))


def _aisle_words(meat: bool) -> set[str]:
    return {
        kw
        for kw, category in _KEYWORDS
        if not is_nonfood_category(category) and (category == "Fleisch & Fisch") is meat
    }


@lru_cache(maxsize=1)
def _food_vocabulary() -> tuple[frozenset[str], frozenset[str]]:
    """(the words for food without meat and fish, those for meat and fish)."""
    animals = {w for kind in (KIND_MEAT, KIND_FISH) for w, _mode in _TABLES[kind].words}
    foods = {w for kind, t in _TABLES.items() if kind != KIND_MEAT for w, _mode in t.words}
    foods |= {w for w, _mode in _PLANT_FOODS} | _aisle_words(False)
    animals |= _aisle_words(True)
    return _single(foods - animals), _single(animals)


@lru_cache(maxsize=1)
def _food_phrases() -> re.Pattern[str]:
    """Foods of two words ("Rote Bete", "Saure Sahne")."""
    tables = {phrase for table in _TABLES.values() for phrase in table.phrases}
    phrases = {p for p in _aisle_words(False) | tables if " " in p} | set(_PLANT_PHRASES)
    return re.compile(rf"\b(?:{'|'.join(sorted(phrases, key=len, reverse=True))})n?\b")


@lru_cache(maxsize=8192)
def _known_word(word: str) -> tuple[bool, bool]:
    """(is the word made of known ones, is one of them a food). A word for meat or fish only
    counts where the tables see it, too: they say what it means ("Sojahack")."""
    foods, animals = _food_vocabulary()
    if {KIND_MEAT, KIND_FISH} & {
        *(kind for hits in _word_hits(word)[:2] for kind, _ in hits),
        *_word_hits(word)[2],
    }:
        foods |= animals
    every = foods | _FOOD_FORMS
    food = made_of(word, every, foods)
    return food or made_of(word, every), food


def _names_food(part: str) -> bool | None:
    """Is every word of a part of an ingredient name a food the rules know? Small words and
    what stands before a food like an adjective ("Allgäuer", "Rote") are left out. None: it
    names nothing ("Größe M")."""
    folded, phrases = _food_phrases().subn(" ", fold(part))
    left = set(folded.split())
    words = re.findall(r"[^\W\d_]+", _FOR_WHAT.sub("", part))
    if any(w[0].isupper() for w in words):
        words = [w for w in words if w[0].isupper()]
    names = [w for w in map(fold, words) if len(w) > 1 and w in left and w not in _FOOD_NOTES]
    if not names:
        return True if phrases else None
    known = [_known_word(w) for w in names]
    return (phrases > 0 or any(food for _, food in known)) and all(
        k or (at < len(names) - 1 and re.search(r"e[nrsm]?$", w) is not None)
        for at, (w, (k, _food)) in enumerate(zip(names, known, strict=True))
    )


@lru_cache(maxsize=4096)
def _food_name(name: str) -> bool:
    if _NO_FOOD.fullmatch(name):  # "Pastasoße"
        return True
    parts = [p for p in _parts(_tidy(name)) if not _STATEMENT.fullmatch(fold(p))]
    known = {_names_food(part) for part in parts}
    return True in known and False not in known


def known_food(name: str, pantry: Iterable[str] = ()) -> bool:
    """Is it known what this ingredient is? Every word of its name is a food the rules know
    – as a whole or in all its parts ("Räuchertofu", not "Käsekrainer" because of its cheese)
    – or it is a pantry item."""
    plain = re.sub(r"\b(?:TK|tiefgekühlte?[rsn]?|gefrorene?[rsn]?)\b[- ]*", "", name).strip()
    return is_pantry_item(plain, list(pantry)) or _food_name(plain)


# --------------------------------------------------------------------------------------
# Free text (the name, the steps and the notes of a recipe the AI wrote)
# --------------------------------------------------------------------------------------
_PASTA = _set(
    "nudel pasta spaghett penne fusilli farfalle tagliatelle makkaroni rigatoni linguin spirelli"
    " vermicelli"
)
_ROLLS = _set("broetchen burgerbun bun buns semmel hamburger")
_FLAT_BREAD = _set("fladen pita naan pide tortilla wrap")
_BREAD = _ROLLS | _FLAT_BREAD | _set("brot toast baguette ciabatta focaccia sandwich")
_CHEESE = _set(
    "kaese mozzarella parmesan parmigian pecorino gouda emmentaler edamer cheddar feta halloumi"
    " ricotta camembert cheese"
)
_CREAM = _set("sahne rahm cremefine kochcreme cream") | {"creme fine"}
_YOGURT = _set("joghurt jogurt yoghurt yogurt")
_CHOCOLATE = frozenset({"schoko", "kuvertuere"})
_MAYO = _set("majon mayo majo aioli")
_CRUMBS = _set("broesel panko panier panade")
_DUMPLINGS = _set("knoedel kloss kloess")
_SAUSAGE = _set("wurst wuerst wiener")
_PRAWNS = _set("garnele shrimp scampi prawn")
# an ingredient that is free of it explains these words of the text, too: the general one
# ("Nudeln" for "glutenfreie Penne") and what is made of it ("Frikadellen" of "veganes
# Hack") – never another special one: "Parmesan" is not the "vegane Käse" of the list
_EXPLAINS: dict[str, tuple[tuple[frozenset[str], frozenset[str]], ...]] = {
    "gluten": (
        (_PASTA, _set("nudel pasta")),
        (_BREAD, _set("brot sandwich crouton crostini bruschetta stulle toast")),
        (_ROLLS, _ROLLS),
        (_FLAT_BREAD, _set("fladen wrap")),
        (_DUMPLINGS, _DUMPLINGS),
        (_CRUMBS, _CRUMBS),
        (
            frozenset({"mehl"}),
            _set("mehl kuchen muffin crepe waffel pizza backteig palatschinke pancake bechamel")
            | _DUMPLINGS,
        ),
    ),
    "laktose": (
        (_CHEESE, _set("kaese cheese")),
        (_CREAM, _CREAM),
        (_YOGURT, _YOGURT),
        (_CHOCOLATE, _CHOCOLATE),
        (frozenset({"milch", "sahne"}), _set("bechamel pudding pancake")),
    ),
    "ei": ((_MAYO, _MAYO),),
    "krebstiere": ((_PRAWNS, _PRAWNS),),
    KIND_FISH: ((_PRAWNS, _PRAWNS), (_set("lachs thunfisch"), frozenset({"fisch"}))),
    KIND_MEAT: (
        (
            frozenset({"hack"}),
            _set("hack fleisch bolognese frikadelle bulette boulette klops koefte cevap"),
        ),
        (_SAUSAGE, _SAUSAGE),
        (_set("schnitzel geschnetzelt steak gulasch"), frozenset({"fleisch"})),
    ),
}
# an ingredient that is another thing than the word alone: "Milch" is not the "Kokosmilch"
# and "Mehl" not the "Mandelmehl" of the list, unless it is "die Milch", "das Mehl"
_WEAK = {("laktose", "milch"): re.compile("kokos"), ("gluten", "mehl"): re.compile("mehl")}
# milk of an animal, whatever else is in the list
_REAL_DAIRY = re.compile(
    r"^(voll|kuh|mager|frisch|heu|weide|alpen|berg|bauern|land|h|ziegen?|schafs?|roh|schlag|sauer"
    r"|butter|dick|natur|hirten|huetten|hart|schnitt|blau|edel|weich|doppelrahm|allgaeuer)$"
)
# in a text the name of a dish that is made of the ingredients: they are checked anyway
_TEXT_DISHES: dict[str, frozenset[str]] = {
    "gluten": _set("frikadelle bulette boulette fleischkuechle bratklops koettbullar bechamel"),
    "laktose": _set(
        "pizza kuchen torte muffin muffins pancake pfannkuchen crepe waffel waffeln gratin eis"
    ),
    "ei": _set(
        "frikadelle bulette boulette fleischkuechle bratklops koettbullar kuchen torte muffin"
        " muffins waffel waffeln pfannkuchen pancake crepe ruehrteig waffelteig"
    )
    | _DUMPLINGS,
    "krebstiere": _set("schnecke schnecken"),
    KIND_FISH: _set("schnecke schnecken"),
    KIND_MEAT: frozenset({"zunge"}),
}
_PLAIN_DOUGH = frozenset({"teig", "ruehrteig", "ausbackteig"})
_TEXT_TOKEN = re.compile(rf"{_RAW_WORD.pattern}|[,()/–]|[.;:!?\n]")
_TEXT_STOP = _set(
    "und oder mit in im ins auf aus zu zum zur an am dann sowie plus dazu bei vom von der die das"
    " den dem des als bis fuer ohne"
)
_TEXT_NOT = re.compile(r"^(ohne|kein\w*|statt|anstatt|anstelle)$")
_TEXT_NO = re.compile(r"^(nicht|kein\w*|nie)$")  # "nicht vegane Butter"
_FREE_WORD = re.compile(
    r"^(gluten|la[ck]tose|milch|ei|nuss|erdnuss|soja|sellerie|senf|sesam)frei$|^vegan$"
    r"|^vegetarisch$"
)


@dataclass(frozen=True)
class _Mention:
    """A flagged word of a text: its hit, the (folded) word around it, "die" / "das" before
    it."""

    hit: Hit
    token: str
    definite: bool = False


def _said_free(tokens: list[str], at: int, kind: str, vegan: bool) -> bool:
    """Does the text itself say that the word is free of it: "glutenfreie Nudeln", "Sahne
    (laktosefrei)", "Vegane Spaghetti Bolognese"?"""

    def frees(folded: str) -> bool:
        if vegan and kind in ("laktose", "ei"):
            return _PLANT_LINE.search(folded) is not None
        return kind in _free_kinds(folded)

    own = fold(tokens[at])
    if frees(own) or (kind == "gluten" and _OTHER_GRAIN.search(own)):
        return True
    first = max(0, at - 3)
    for index in range(at - 1, first - 1, -1):
        folded = fold(tokens[index])
        if not folded or folded in _TEXT_STOP:
            break
        if frees(folded):
            return index == 0 or not _TEXT_NO.match(fold(tokens[index - 1]))
    # "Sahne (laktosefrei)", not "Butter (vegan: Margarine)"
    after = tokens[at + 1 : at + 4]
    if len(after) < 2 or after[0] not in "(,":
        return False
    ends = after[2] in ("),.;!" if after[0] == "(" else ",.;!") if len(after) > 2 else True
    word = fold(after[1])
    return ends and _FREE_WORD.match(word) is not None and frees(word)


def _said_not(tokens: list[str], at: int) -> bool:
    """ "ohne Speck", "statt der Butter", "statt mit Mehl", "keine gehackten Nüsse"."""
    for token in reversed(tokens[max(0, at - 4) : at]):
        folded = fold(token)
        if _TEXT_NOT.match(folded):
            return True
        small = folded in ("von", "vom", "der", "die", "das", "den", "dem", "des", "mit", "in")
        if not small and not (token.islower() and re.search(r"e[nrsm]?$", folded)):
            return False
    return False


def _text_hits(text: str, kinds: Iterable[str], vegan: bool) -> tuple[set[_Mention], set[Hit]]:
    """What a text names, and the hits it says it is free of."""
    text = _tidy(text)
    found: set[_Mention] = set()
    free: set[Hit] = set()
    matches = list(_TEXT_TOKEN.finditer(text))
    tokens = [m.group() for m in matches]
    folded = [fold(t) for t in tokens]
    for at, token in enumerate(tokens):
        if not folded[at]:
            continue
        has, loose, _other = _word_hits(token)
        hits = {hit for hit in has if hit[0] in kinds}
        rest = " ".join(folded[at : at + 4]) + " "
        hits |= {
            (kind, phrase)
            for kind in kinds
            for phrase in _TABLES[kind].phrases
            if rest.startswith(f"{phrase} ")
        }
        if KIND_MEAT in kinds and _GEHACKTES.match(text, matches[at].start()):
            hits.add((KIND_MEAT, "hack"))
        if folded[at] in _PLAIN_DOUGH:
            hits.discard(("gluten", "teig"))
        free |= loose
        definite = at > 0 and folded[at - 1] in ("die", "der", "das", "dem", "beim", "zum", "ins")
        for hit in hits:
            if hit[1] in _TEXT_DISHES.get(hit[0], ()) or _said_not(tokens, at):
                continue
            if _said_free(tokens, at, hit[0], vegan):
                free.add(hit)
            else:
                found.add(_Mention(hit, folded[at].replace(" ", ""), definite))
    return found, free


def text_conflicts(recipe: Mapping[str, Any], profile: Profile) -> list[str]:
    """The allergens and the kinds of food ("fleisch", "pescetarisch", "tierisch") that the
    household avoids and that the name, a step or a note of a recipe names – a recipe the AI
    wrote can serve bacon that is not in its list. A word counts unless it stands for an
    ingredient that is free of it ("Sahne" for "Hafersahne", "Nudeln" for "glutenfreie
    Nudeln")."""
    needs = _DIET_NEEDS.get(profile.diet, 0)
    kinds = set(profile.allergies) & _ALLERGEN_TABLES.keys()
    kinds |= {KIND_MEAT} if needs >= _DIET_NEEDS[DIET_PESCE] else set()
    kinds |= {KIND_FISH} if needs >= _DIET_NEEDS[DIET_VEGGIE] else set()
    vegan = needs >= _DIET_NEEDS[DIET_VEGAN]
    kinds |= {KIND_ANIMAL, "laktose", "ei"} if vegan else set()
    if not kinds:
        return []
    raw = _raw_lines(recipe)
    known: set[Hit] = set()  # explained by an ingredient or the name
    weak: set[Hit] = set()
    listed: set[tuple[str, str]] = set()  # (kind, word of an ingredient that is free of it)
    for name, note in raw:
        line = _ingredient(name, note)
        folded = said_of(name, note)
        for hit in line.free:
            other = _WEAK.get(hit)
            strong = other is None or not other.search(folded) or hit[0] in _free_kinds(folded)
            (known if strong else weak).add(hit)
        listed |= {(kind, word) for kind, _ in line.free - line.has for word in folded.split()}
        if line.words(KIND_FISH):
            known |= {(KIND_MEAT, word) for word in _SHAPE_WORDS}  # "die Filets"
        if "tamari" in fold(name).split():
            known |= {("gluten", w) for w in ("sojaso", "sojasau", "soja sauce")}
    found, free = _text_hits(str(recipe.get("name") or ""), kinds, vegan)
    known |= free
    for text in [*(note for _, note in raw if note), *(recipe.get("steps") or [])]:
        found |= _text_hits(str(text), kinds, vegan)[0]
    for kind, groups in _EXPLAINS.items():
        words = {word for k, word in known if k == kind}
        for needed, gives in groups:
            if words & needed:
                known |= {(kind, word) for word in gives}

    def explained(mention: _Mention) -> bool:
        kind, word = mention.hit
        if (kind, mention.token) in listed:
            return True  # the word of the list itself ("laktosefreie Vollmilch")
        before = mention.token.partition(word)[0]
        if kind == "laktose" and _REAL_DAIRY.match(before):
            return False
        return mention.hit in known or (mention.hit in weak and mention.definite)

    return sorted({mention.hit[0] for mention in found if not explained(mention)})


def _devices(tags: set[str], steps: list[str], name: str) -> tuple[frozenset[str], ...]:
    groups: list[frozenset[str]] = []

    def add(group: Iterable[str]) -> None:
        g = frozenset(group)
        if g and g not in groups:
            groups.append(g)

    def needed(device: str) -> bool:
        return any(device in g for g in groups)

    grill_tag = "grillen" in tags or "grill" in tags
    for step in steps:
        found: dict[str, bool] = {}  # device -> only mentioned after an "oder"
        for device, pattern in _DEVICE_PATTERNS.items():
            for match in pattern.finditer(step):
                if device == DEVICE_GRILL:
                    around = step[max(0, match.start() - 8) : match.end() + 8]
                    if _GRILL_NOT.search(around) or not grill_tag:
                        continue
                before = " ".join(step[: match.start()].split()[-4:])
                alt = bool(_ALT.search(before))
                found[device] = found.get(device, True) and alt
        if not found:
            continue
        required = {d for d, alt in found.items() if not alt}
        optional = {d for d, alt in found.items() if alt}
        if optional and required:
            add(required | optional)  # "im Ofen oder in der Mikrowelle": either
        elif len(optional) > 1:
            add(optional)  # "in die Glut oder auf den Grill … (oder im Ofen)"
        elif optional:
            add(optional | {DEVICE_STOVE})  # "… braten (oder im Ofen backen)"
        else:
            for device in required:
                add({device})
    for tag, device in _TAG_DEVICES.items():
        if tag in tags and not needed(device):
            add({device})
    if re.search(r"(^| )fondue", name) and not needed(DEVICE_FONDUE):
        add({DEVICE_FONDUE})
    if re.search(r"(^| )raclette( |$)", name) and not needed(DEVICE_RACLETTE):
        add({DEVICE_RACLETTE})
    if re.search(r"(^| )waffel(n)?( |$)", name) and not needed(DEVICE_WAFFLE):
        add({DEVICE_WAFFLE})
    # the stove only counts when a step names it (pan, pot, simmering …)
    return tuple(groups)


def _cuisines(tags: set[str], name: str = "") -> set[str]:
    found = {c for c, words in _CUISINE_TAGS.items() if tags & set(words)}
    if "pasta" in tags and not found and not _NOT_ITALIAN.search(name):
        found.add("italienisch")  # a pasta dish without another cuisine
    if "klassiker" in tags and not found:
        found.add("deutsch")
    return found


def _flavors(tags: set[str], names: list[str], name: str) -> set[str]:
    found: set[str] = set()
    for flavor, words in _FLAVOR_TAGS.items():
        if tags & set(words):
            found.add(flavor)
    for flavor, words in _FLAVOR_NAME.items():
        if any(w in name for w in words):
            found.add(flavor)
    for flavor, words in _FLAVOR_WORDS.items():
        hits = sum(1 for n in names if any(w in n for w in words))
        if hits >= (2 if flavor in ("frisch", "wuerzig", "herzhaft") else 1):
            found.add(flavor)
    if "suess" in found:
        found.discard("herzhaft")
        found.discard("deftig")
    if "scharf" in found:
        found.discard("mild")
    return found


# --------------------------------------------------------------------------------------
# Public helpers
# --------------------------------------------------------------------------------------
def recipe_diet(recipe: Mapping[str, Any]) -> str:
    """vegan, vegetarisch, pescetarisch (fish or seafood, no meat) or fleisch."""
    return recipe_info(recipe).diet


def recipe_allergens(recipe: Mapping[str, Any]) -> set[str]:
    """The allergens (ALLERGENS ids) of a recipe's ingredients."""
    return set(recipe_info(recipe).allergens)


def recipe_devices(recipe: Mapping[str, Any]) -> list[frozenset[str]]:
    """What a recipe needs: groups of alternatives, each group needs one of its devices."""
    return list(recipe_info(recipe).devices)


def recipe_cuisines(recipe: Mapping[str, Any]) -> set[str]:
    """The cuisines (CUISINES ids) of a recipe (by its tags)."""
    return set(recipe_info(recipe).cuisines)


def recipe_flavors(recipe: Mapping[str, Any]) -> set[str]:
    """The flavours (FLAVORS ids) of a recipe (tags, name, ingredients; modest)."""
    return set(recipe_info(recipe).flavors)


def missing_devices(recipe: Mapping[str, Any], kitchen: Iterable[str]) -> list[str]:
    """The devices a recipe needs that the kitchen lacks (one per unmet group)."""
    have = set(kitchen)
    missing = []
    for group in recipe_info(recipe).devices:
        if not group & have:
            missing.append(sorted(group, key=DEVICES.index)[0])
    return missing


def diet_allows(recipe_kind_of_diet: str, diet: str) -> bool:
    """True if a recipe of this kind (recipe_diet()) fits the diet."""
    return _RECIPE_RANK.get(recipe_kind_of_diet, 0) >= _DIET_NEEDS.get(diet, 0)


# how strict a diet is (the strictest one at the table decides)
_DIET_STRICT = {DIET_ALL: 0, DIET_FLEXI: 1, DIET_PESCE: 2, DIET_VEGGIE: 3, DIET_VEGAN: 4}


@dataclass(frozen=True)
class Person:
    """The taste of one person at the table (1.5.1, people.py): a Home Assistant user or
    a person without login. name is the short name of the reasons ("Sam"); the household
    values ("Für alle") are a Person without a name."""

    id: str = ""
    name: str = ""
    diet: str = DIET_ALL
    allergies: frozenset[str] = frozenset()
    cuisines: frozenset[str] = frozenset()
    flavors: frozenset[str] = frozenset()
    dislikes: tuple[str, ...] = ()
    favorites: tuple[str, ...] = ()
    favorite_recipes: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Profile:
    """The profile options of the manager (see profile_from_options()).

    diet, allergies, cuisines, flavors and excluded are the merged values of the
    household ("Für alle", base) and everybody who eats along (people): the strictest
    diet, the unions of the rest."""

    diet: str = DIET_ALL
    allergies: frozenset[str] = frozenset()
    cuisines: frozenset[str] = frozenset()
    flavors: frozenset[str] = frozenset()
    kitchen: frozenset[str] = frozenset(DEFAULT_KITCHEN)
    cook_days: frozenset[str] = frozenset(WEEKDAYS)
    weekday_time: int = 0
    weekend_time: int = 0
    excluded: tuple[str, ...] = field(default=())
    base: Person | None = None
    people: tuple[Person, ...] = ()

    def voters(self) -> tuple[Person, ...]:
        """The household values first, then the people (a profile without people data:
        the merged values are the household's)."""
        base = self.base or Person(
            diet=self.diet,
            allergies=self.allergies,
            cuisines=self.cuisines,
            flavors=self.flavors,
            dislikes=self.excluded,
        )
        return (base, *self.people)

    def time_limit(self, day: date) -> int:
        """The time limit of a day in minutes (0 = none)."""
        return self.weekend_time if day.weekday() >= 5 else self.weekday_time

    def cooks_on(self, day: date) -> bool:
        """True if the household cooks on that day (main meals)."""
        return WEEKDAYS[day.weekday()] in self.cook_days

    def export(self) -> dict[str, Any]:
        """For the panel and the AI (no personal data: preferences only)."""
        return {
            "diet": self.diet,
            "allergies": sorted(self.allergies, key=ALLERGENS.index),
            "cuisines": sorted(self.cuisines, key=CUISINES.index),
            "flavors": sorted(self.flavors, key=FLAVORS.index),
            "kitchen": sorted(self.kitchen, key=DEVICES.index),
            "cook_days": [d for d in WEEKDAYS if d in self.cook_days],
            "weekday_time": self.weekday_time,
            "weekend_time": self.weekend_time,
        }


def _choice_set(value: Any, allowed: list[str], default: Iterable[str] = ()) -> frozenset[str]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return frozenset(default)
    return frozenset(v for v in value if v in allowed)


def _minutes(value: Any) -> int:
    try:
        number = int(float(value or 0))
    except (TypeError, ValueError):
        return 0
    return min(max(number, TIME_RANGE[0]), TIME_RANGE[1])


def strictest_diet(diets: Iterable[str]) -> str:
    """The strictest of some diets (vegan > vegetarisch > pescetarisch > flexitarisch >
    alles)."""
    return max((d for d in diets if d in DIETS), key=_DIET_STRICT.__getitem__, default=DIET_ALL)


def _unique(items: Iterable[str]) -> tuple[str, ...]:
    """Words without repeats (folded), in their order."""
    seen: set[str] = set()
    result = []
    for item in items:
        text = str(item or "").strip()
        key = fold(text)
        if key and key not in seen:
            seen.add(key)
            result.append(text)
    return tuple(result)


def profile_from_options(
    options: Mapping[str, Any], excluded: Iterable[str] = (), people: Iterable[Person] = ()
) -> Profile:
    """The profile of the options (missing or broken values: the defaults = the old
    behaviour) merged with the people who eat along (1.5.1, people.table_people()): the
    one place where the household and the personal tastes come together – dislikes and
    allergies are unions (hard filters), the diet is the strictest one, liked cuisines,
    flavours and favourites add up (profile_score())."""
    from .const import (
        CONF_ALLERGIES,
        CONF_COOK_DAYS,
        CONF_DIET,
        CONF_KITCHEN,
        CONF_LIKED_CUISINES,
        CONF_LIKED_FLAVORS,
        CONF_WEEKDAY_TIME,
        CONF_WEEKEND_TIME,
    )

    diet = options.get(CONF_DIET)
    kitchen = options.get(CONF_KITCHEN)
    cook_days = _choice_set(options.get(CONF_COOK_DAYS), WEEKDAYS, WEEKDAYS)
    base = Person(
        diet=diet if diet in DIETS else DIET_ALL,
        allergies=_choice_set(options.get(CONF_ALLERGIES), ALLERGENS),
        cuisines=_choice_set(options.get(CONF_LIKED_CUISINES), CUISINES),
        flavors=_choice_set(options.get(CONF_LIKED_FLAVORS), FLAVORS),
        dislikes=tuple(excluded),
    )
    table = tuple(people)
    everyone = (base, *table)
    return Profile(
        diet=strictest_diet(p.diet for p in everyone),
        allergies=frozenset().union(*(p.allergies for p in everyone)),
        cuisines=frozenset().union(*(p.cuisines for p in everyone)),
        flavors=frozenset().union(*(p.flavors for p in everyone)),
        kitchen=_choice_set(kitchen, DEVICES, DEFAULT_KITCHEN)
        if isinstance(kitchen, (list, tuple))
        else frozenset(DEFAULT_KITCHEN),
        cook_days=cook_days or frozenset(WEEKDAYS),
        weekday_time=_minutes(options.get(CONF_WEEKDAY_TIME)),
        weekend_time=_minutes(options.get(CONF_WEEKEND_TIME)),
        excluded=_unique(d for p in everyone for d in p.dislikes) if table else base.dislikes,
        base=base if table else None,
        people=table,
    )


# somebody who does not like olives still eats what is fried in olive oil
_NOT_MEANT = {"oliven": "olivenoel", "olive": "olivenoel"}


def _contains(key: str, name: str) -> bool:
    """The folded word in an ingredient name (not "Oliven" in "Olivenöl")."""
    text = fold(name)
    if key in _NOT_MEANT:
        text = text.replace(_NOT_MEANT[key], " ")
    return key in text


def excluded_hits(recipe: Mapping[str, Any], excluded: Iterable[str]) -> list[str]:
    """The excluded tags or ingredients ("Pilze", "Fisch") a recipe has (the rule of 1.0:
    a tag, or an ingredient that is or contains the word)."""
    items = [e for e in excluded if e]
    if not items:
        return []
    tags = {fold(str(t)) for t in recipe.get("tags") or []}
    names = [
        str(i.get("name") or "") if isinstance(i, dict) else str(i)
        for i in recipe.get("ingredients") or []
    ]
    hits = []
    for item in items:
        key = fold(item)
        if not key:
            continue
        if key in tags or any(is_pantry_item(n, [item]) or _contains(key, n) for n in names):
            hits.append(item)
    return hits


def diet_reason(recipe_diet_kind: str, diet: str) -> str:
    """The German badge of a recipe that does not fit the diet ("🥩 nicht vegetarisch")."""
    emoji = "🐟" if recipe_diet_kind == RECIPE_FISH else "🥩"
    if diet == DIET_VEGAN and recipe_diet_kind == RECIPE_VEGGIE:
        emoji = "🧀"
    return f"{emoji} nicht {diet}"


def profile_filter(
    recipe: Mapping[str, Any], profile: Profile, devices: bool = True
) -> tuple[bool, list[str]]:
    """The hard rules of the profile: (ok, reasons) – diet, allergies, excluded
    ingredients and (devices True) missing kitchen devices. Reasons are short German
    badges ("🥩 nicht vegetarisch", "⚠️ Gluten", "🚫 Pilze", "🔥 braucht Backofen")."""
    reasons = profile_conflicts(recipe, profile, devices=devices)
    return not reasons, reasons


def _names(names: Iterable[str]) -> str:
    """ "Sam", "Sam und Alex", "Sam, Alex und Kim"."""
    items = list(dict.fromkeys(n for n in names if n))
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} und {items[-1]}"


# "Sam mag keinen Fisch / kein Fleisch / keine Pilze": the article of the usual words
# (everything else, the plurals above all: "keine")
_MASCULINE = re.compile(
    r"(fisch|lachs|kaese|kase|salat|kohl|lauch|spinat|brokkoli|spargel|kuerbis|kurbis"
    r"|sellerie|fenchel|koriander|ingwer|schinken|speck|quark|joghurt|tofu|senf|essig"
    r"|honig|reis|mais|kuemmel|kummel|dill|kaffee|alkohol|wein|rosmarin|thymian|zimt"
    r"|rhabarber|rettich|mangold|chicoree|rucola|porree|aal|hering|kohlrabi)$"
)
_NEUTER = re.compile(
    r"(fleisch|^ei|gemuese|gemuse|obst|brot|haehnchen|hahnchen|huhn|rind|schwein|lamm"
    r"|wild|kalb|hack|kraut|bier|muesli|musli|curry|chili|sushi|gefluegel|geflugel|mett"
    r"|tatar|basilikum|marzipan)$"
)


def _none_of(word: str) -> str:
    """ "keine Pilze", "keinen Fisch", "kein Fleisch"."""
    key = fold(word)
    if _NEUTER.search(key):
        return f"kein {word}"
    if _MASCULINE.search(key):
        return f"keinen {word}"
    return f"keine {word}"


def profile_conflicts(
    recipe: Mapping[str, Any], profile: Profile, devices: bool = True
) -> list[str]:
    """profile_filter()'s reasons only. A rule of the household reads as before ("⚠️
    Gluten", "🚫 Pilze"), a personal one names the person ("⚠️ Sam: Gluten", "🙅 Sam mag
    keine Pilze", "🥩 Sam: nicht vegetarisch")."""
    info = recipe_info(recipe)
    reasons: list[str] = []
    base, *people = profile.voters()
    if not diet_allows(info.diet, profile.diet):
        if not diet_allows(info.diet, base.diet):
            reasons.append(diet_reason(info.diet, base.diet))
        else:
            against = [p for p in people if not diet_allows(info.diet, p.diet)]
            strict = strictest_diet(p.diet for p in against)
            emoji, _, text = diet_reason(info.diet, strict).partition(" ")
            reasons.append(f"{emoji} {_names(p.name for p in against)}: {text}")
    for allergen in ALLERGENS:
        if allergen not in info.allergens or allergen not in profile.allergies:
            continue
        label = ALLERGEN_NAMES[allergen]
        if allergen in base.allergies:
            reasons.append(f"⚠️ {label}")
        else:
            who = _names(p.name for p in people if allergen in p.allergies)
            reasons.append(f"⚠️ {who}: {label}")
    hits = excluded_hits(recipe, base.dislikes)
    reasons.extend(f"🚫 {hit}" for hit in hits)
    if people:
        seen = {fold(h) for h in hits}
        personal: dict[str, tuple[str, list[str]]] = {}
        for person in people:
            for hit in excluded_hits(recipe, person.dislikes):
                if fold(hit) not in seen:
                    personal.setdefault(fold(hit), (hit, []))[1].append(person.name)
        for hit, names in personal.values():
            verb = "mögen" if len(set(names)) > 1 else "mag"
            reasons.append(f"🙅 {_names(names)} {verb} {_none_of(hit)}")
    if devices:
        reasons.extend(
            f"🔥 braucht {DEVICE_NAMES[d]}" for d in missing_devices(recipe, profile.kitchen)
        )
    return reasons


# the boosts of profile_score()
BOOST_CUISINE = 0.6
BOOST_FLAVOR = 0.25
BOOST_FAVORITE = 1.5  # a favourite dish of somebody ("Lieblingsessen")
BOOST_FAVORITE_FOOD = 0.5  # a favourite food among the ingredients
SCORE_MAX = 6.0


def _mentions(wish: str, text: str) -> bool:
    """True if a wish ("Lasagne", "Nudeln") is in a name ("Gemüse-Lasagne",
    "Nudelauflauf")."""
    key = fold(wish)
    if not key:
        return False
    folded = fold(text)
    if key in folded:
        return True
    single = ingredient_key(wish)
    return len(single) >= 4 and single in folded


def favorite_hit(recipe: Mapping[str, Any], person: Person) -> tuple[str, str] | None:
    """Why a recipe is a favourite of a person: ("dish", "") for a favourite recipe,
    ("dish", "Lasagne") for a favourite dish in the name or the tags, ("food", "Käse")
    for a favourite food among the ingredients, None otherwise."""
    if recipe.get("id") and recipe.get("id") in person.favorite_recipes:
        return ("dish", "")
    if not person.favorites:
        return None
    name = str(recipe.get("name") or "")
    tags = {fold(str(t)) for t in recipe.get("tags") or []}
    for wish in person.favorites:
        if _mentions(wish, name) or fold(wish) in tags:
            return ("dish", wish)
    lines = [n for n, _ in _raw_lines(recipe)]
    for wish in person.favorites:
        if any(_mentions(wish, line) for line in lines):
            return ("food", wish)
    return None


def profile_score(recipe: Mapping[str, Any], profile: Profile) -> float:
    """The soft boost of liked cuisines, flavours and favourites (1.0 = neutral). The
    household and every person at the table add up: a dish two people like wins over one
    that only one likes; a favourite dish gets a clear boost."""
    voters = profile.voters()
    if profile.diet != DIET_FLEXI and not any(
        p.cuisines or p.flavors or p.favorites or p.favorite_recipes for p in voters
    ):
        return 1.0
    info = recipe_info(recipe)
    score = 1.0
    for person in voters:
        if person.cuisines and info.cuisines & person.cuisines:
            score += BOOST_CUISINE
        if person.flavors:
            score += BOOST_FLAVOR * min(2, len(info.flavors & person.flavors))
        if (person.favorites or person.favorite_recipes) and (hit := favorite_hit(recipe, person)):
            score += BOOST_FAVORITE if hit[0] == "dish" else BOOST_FAVORITE_FOOD
    score = min(score, SCORE_MAX)
    if profile.diet == DIET_FLEXI and info.diet == RECIPE_MEAT:
        score *= 0.6  # flexitarian: meat now and then
    return score


def profile_likes(
    recipe: Mapping[str, Any], profile: Profile, personal_only: bool = False
) -> list[str]:
    """Why somebody likes a recipe (German badges): "⭐ Lieblingsessen von Sam", "😋 Alex
    liebt Italienisch", "😋 Sam liebt Käse"; a liked cuisine of the household: "😋
    Italienisch" (not with personal_only)."""
    base, *people = profile.voters()
    info = recipe_info(recipe)
    likes: list[str] = []
    dish: list[str] = []
    foods: dict[str, tuple[str, list[str]]] = {}
    for person in people:
        hit = favorite_hit(recipe, person)
        if hit is None:
            continue
        if hit[0] == "dish":
            dish.append(person.name)
        else:
            foods.setdefault(fold(hit[1]), (hit[1], []))[1].append(person.name)
    if dish:
        likes.append(f"⭐ Lieblingsessen von {_names(dish)}")
    liked = [c for c in CUISINES if c in info.cuisines and c in profile.cuisines]
    if liked:
        first = liked[0]
        label = CUISINE_NAMES[first].split(" /")[0]
        fans = [p.name for p in people if first in p.cuisines]
        if fans:
            verb = "lieben" if len(set(fans)) > 1 else "liebt"
            likes.append(f"😋 {_names(fans)} {verb} {label}")
        elif not personal_only and first in base.cuisines:
            likes.append(f"😋 {label}")
    for food, fans in foods.values():
        verb = "lieben" if len(set(fans)) > 1 else "liebt"
        likes.append(f"😋 {_names(fans)} {verb} {food}")
    return likes


def is_meat(recipe: Mapping[str, Any]) -> bool:
    """True for a meat dish (recipe_diet() fleisch)."""
    return recipe_info(recipe).diet == RECIPE_MEAT


def has_meat(recipe: Mapping[str, Any]) -> bool:
    """True for a dish with meat on the plate (1.10.0, "Fleisch auf dem Plan"): not only in
    its broth."""
    if not is_meat(recipe):
        return False
    lines = [(name, note) for name, note in _raw_lines(recipe)]
    solid = [{"name": n, "note": note} for n, note in lines if not _BROTH.search(fold(n))]
    return len(solid) == len(lines) or is_meat({**recipe, "ingredients": solid})


def eats_meat(profile: Profile) -> bool:
    """Is meat on the table at all (the diets alles and flexitarisch, and nobody has "Fleisch"
    among what is never cooked)?"""
    return profile.diet in (DIET_ALL, DIET_FLEXI) and not excluded_hits(
        {"ingredients": ["Fleisch"]}, profile.excluded
    )


def is_ready_meal(recipe: Mapping[str, Any]) -> bool:
    """True for a ready meal (tag Fertiggericht)."""
    return READY_MEAL_TAG in {fold(str(t)) for t in recipe.get("tags") or []}


def summary_texts(profile: Profile) -> dict[str, Any]:
    """The profile in German words (AI payloads; no names, of typed favourites only their
    food words)."""
    return {
        "ernaehrung": DIET_NAMES.get(profile.diet, profile.diet),
        "allergien": [ALLERGEN_NAMES[a] for a in ALLERGENS if a in profile.allergies],
        "kuechen": [CUISINE_NAMES[c] for c in CUISINES if c in profile.cuisines],
        "aromen": [FLAVOR_NAMES[f] for f in FLAVORS if f in profile.flavors],
        "geraete": [DEVICE_NAMES[d] for d in DEVICES if d in profile.kitchen],
        "kochtage": [WEEKDAY_SHORT[d] for d in WEEKDAYS if d in profile.cook_days],
        "zeit_werktags_min": profile.weekday_time or None,
        "zeit_wochenende_min": profile.weekend_time or None,
        **({"personen": people_texts(profile)} if profile.people else {}),
    }


def food_texts(profile: Profile, texts: Iterable[str]) -> list[str]:
    """What the AI is told of typed foods and dishes ("Samuels Lasagne" -> "Lasagne"):
    without the names of the household, nothing for a text without food."""
    from .ai import food_words  # ai.py imports this module

    names = {word for person in profile.people for word in fold(person.name).split()}
    return list(dict.fromkeys(filter(None, (food_words(text, names) for text in texts))))


def person_texts(person: Person, profile: Profile | None = None) -> dict[str, Any]:
    """The taste of a person in German words (only what is set)."""
    household = profile or Profile(people=(person,))
    texts: dict[str, Any] = {
        "ernaehrung": DIET_NAMES.get(person.diet, person.diet) if person.diet != DIET_ALL else "",
        "allergien": [ALLERGEN_NAMES[a] for a in ALLERGENS if a in person.allergies],
        "mag_nicht": food_texts(household, person.dislikes),
        "lieblingsessen": food_texts(household, person.favorites),
        "kuechen": [CUISINE_NAMES[c] for c in CUISINES if c in person.cuisines],
        "aromen": [FLAVOR_NAMES[f] for f in FLAVORS if f in person.flavors],
    }
    return {key: value for key, value in texts.items() if value}


def people_texts(profile: Profile) -> list[dict[str, Any]]:
    """Who eats along, for the AI: "Person 1" and the preferences – never a name (1.9.0)."""
    return [
        {"name": f"Person {number}", **person_texts(person, profile)}
        for number, person in enumerate(profile.people, 1)
    ]


__all__ = [
    "ALLERGENS",
    "CUISINES",
    "DEFAULT_COOK_DAYS",
    "DEFAULT_KITCHEN",
    "DEVICES",
    "DIETS",
    "FLAVORS",
    "TIME_CHOICES",
    "WEEKDAYS",
    "Person",
    "Profile",
    "excluded_hits",
    "favorite_hit",
    "food_texts",
    "free_of",
    "known_food",
    "missing_devices",
    "profile_conflicts",
    "profile_filter",
    "profile_from_options",
    "profile_likes",
    "profile_score",
    "recipe_allergens",
    "recipe_cuisines",
    "recipe_devices",
    "recipe_diet",
    "recipe_flavors",
    "recipe_info",
    "recipe_minutes",
    "says_diet",
    "strictest_diet",
    "sure_note",
    "table_words",
    "text_allergens",
    "text_conflicts",
]
