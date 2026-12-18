/* Minimal derived card reference data for the AP planner.
   Names, AP costs by level, category/keyword labels, starter decks, and rules only. */
(function(root){
  root.AP_PLANNER_DATA = {
    "version": 1,
    "source": "Demo battle tables (local extraction)",
    "rules": {
      "HandMax": 12,
      "DrawNumber": 5,
      "DeckMax": 10,
      "SameCommandMax": 4,
      "DeckEditCommandMaxPerCategory": 8
    },
    "servants": [
      {
        "id": "SeNer",
        "name": "Saber (Nero)",
        "cards": [
          {
            "name": "Aestus Domus Aurea",
            "costByLevel": {
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Attack Boost",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Back Attack",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Disturb",
            "keyword": "None"
          },
          {
            "name": "Blazing Order",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Blooming Roses",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Come to me, O flames!",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Conserve Mana",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Destiny's Trick",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Ember",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Extra Attack",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Finale Blow!",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Flame Storm",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Flame"
          },
          {
            "name": "Flame Stratagem",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Flash Edge",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Flawless Rose",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Flower Storm",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Rose"
          },
          {
            "name": "Gilded Blade: Destruction",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Gilded Blade: Wave",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Gladii Sonus Plausorum",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Great Rose",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Guard & Blast",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Guard Supply",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Hard Strike",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Ignis Armor",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "Flame"
          },
          {
            "name": "Ignis Blade",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Flame"
          },
          {
            "name": "Imperial Privilege: Swordplay",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Instant Guard",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Invictus Spiritus",
            "costByLevel": {
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Laus Saint Claudius",
            "costByLevel": {
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Mana Advancement",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Perfect Rose",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Quick Draw",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Rosa Ictus",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "Rose"
          },
          {
            "name": "Rosa Shield",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "Rose"
          },
          {
            "name": "Rosa Slash",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "Rose"
          },
          {
            "name": "Rose",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Rose Display",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Rose Spectacle",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "Rose"
          },
          {
            "name": "Slash",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Sonic Edge",
            "costByLevel": {
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Spin Kick",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Tactical Guard",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Tre Fontane Ardent",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Tre Fontane Curatio",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Rose"
          },
          {
            "name": "Tre Fontane Tempestis",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Flame"
          },
          {
            "name": "Vorpal Blade",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          }
        ],
        "starterDeck": {
          "size": 13,
          "totalCost": 12,
          "slots": [
            {
              "name": "Slash",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Slash",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Slash",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Slash",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Hard Strike",
              "cost": 2,
              "level": 1
            },
            {
              "name": "Flash Edge",
              "cost": 0,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Rosa Shield",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Guard & Blast",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Rose Display",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Rose Display",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Spin Kick",
              "cost": 0,
              "level": 1
            }
          ]
        }
      },
      {
        "id": "SeEmi",
        "name": "Archer (Emiya)",
        "cards": [
          {
            "name": "Arrow Rain",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Attack Boost",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Azoth",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Back Attack",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Disturb",
            "keyword": "None"
          },
          {
            "name": "Battle Perception",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Caladbolg II",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Conserve Mana",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Continuous Projection",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Cross Slice",
            "costByLevel": {
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Doujigiri Yasutsuna",
            "costByLevel": {
              "1": 3,
              "2": 3,
              "3": 3,
              "4": 3,
              "5": 3,
              "6": 3
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Dregs",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Disturb",
            "keyword": "None"
          },
          {
            "name": "Ever-Victorious",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Extra Attack",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Finale Blow",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Giant-Slayer Longbow",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Guard & Blast",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Guard Supply",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Hauteclaire",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Hrunting",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Hurricane Slice",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Iga Shuriken",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Instant Guard",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Ironclad Protection",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Kanshou and Bakuya",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Mana Preservation",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Projection: Archery",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Projection: Blades",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Projection: Noble Phantasm",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Quick Draw",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Reinforcement",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Rho Five Aias",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Rho Seven Aias",
            "costByLevel": {
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Ridill",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "NoblePhantasm"
          },
          {
            "name": "Snipe",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Spare Blades",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Spare Mana",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Spare Tactics",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Structure Reinforcement",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Sword Slice",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Tactical Guard",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Trace On",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Twin Blade Frenzy",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Unlimited Blade Works",
            "costByLevel": {
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Vital Slice",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          }
        ],
        "starterDeck": {
          "size": 13,
          "totalCost": 14,
          "slots": [
            {
              "name": "Sword Slice",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Sword Slice",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Sword Slice",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Sword Slice",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Hurricane Slice",
              "cost": 0,
              "level": 1
            },
            {
              "name": "Snipe",
              "cost": 2,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Ironclad Protection",
              "cost": 2,
              "level": 1
            },
            {
              "name": "Guard & Blast",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Projection: Blades",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Projection: Blades",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Mana Preservation",
              "cost": 1,
              "level": 1
            }
          ]
        }
      },
      {
        "id": "SeTam",
        "name": "Caster (Tamamo)",
        "cards": [
          {
            "name": "Alchemy Bomb Talisman",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Attack Boost",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Back Attack",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Disturb",
            "keyword": "None"
          },
          {
            "name": "Blazing Barrage",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Fire"
          },
          {
            "name": "Blizzard",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "Ice"
          },
          {
            "name": "Conserve Mana",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Curse: Chaos Heaven",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Wind"
          },
          {
            "name": "Curse: Fiery Heaven",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Fire"
          },
          {
            "name": "Curse: Flames",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Curse: Frigid Heaven",
            "costByLevel": {
              "1": 1,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "Ice"
          },
          {
            "name": "Curse: Gale Call",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "Wind"
          },
          {
            "name": "Curse: Icy Flame Call",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Curse: Wind",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Eightfold Blessing of Amaterasu",
            "costByLevel": {
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Finishing Blow!",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Special",
            "keyword": "None"
          },
          {
            "name": "Flame Wheel",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 0
            },
            "category": "Attack",
            "keyword": "Fire"
          },
          {
            "name": "Flame's Protection",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 0
            },
            "category": "Defense",
            "keyword": "Fire"
          },
          {
            "name": "Frost Strike",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Ice"
          },
          {
            "name": "Giant Ice Block",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "Ice"
          },
          {
            "name": "Great Curse: Gale Barrier",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "Wind"
          },
          {
            "name": "Great Curse: Glowing Blaze",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Fire"
          },
          {
            "name": "Great Curse: Pale Fog",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "Ice"
          },
          {
            "name": "Guard & Blast",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Guard Supply",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Ice Crystals",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "Ice"
          },
          {
            "name": "Inferno",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "Fire"
          },
          {
            "name": "Instant Bomb Talisman",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Instant Guard",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Land of the Torn Blossom",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Mantra: Aphotic Cave",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Mantra: Bestial Sky",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Mantra: Outer Abyss",
            "costByLevel": {
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Quick Draw",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Quick Jab",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Scattered Frost Petals",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Ice"
          },
          {
            "name": "Skyward Strike",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "Wind"
          },
          {
            "name": "Soul Breath",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Tactical Guard",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "None"
          },
          {
            "name": "Tail Whip",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Skill",
            "keyword": "None"
          },
          {
            "name": "Vital Strike",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Whirlwind Kick",
            "costByLevel": {
              "1": 2,
              "2": 2,
              "3": 2,
              "4": 2,
              "5": 2,
              "6": 2
            },
            "category": "Attack",
            "keyword": "None"
          },
          {
            "name": "Wind Blade",
            "costByLevel": {
              "1": 0,
              "2": 0,
              "3": 0,
              "4": 0,
              "5": 0,
              "6": 0
            },
            "category": "Attack",
            "keyword": "Wind"
          },
          {
            "name": "Wind's Protection",
            "costByLevel": {
              "1": 1,
              "2": 1,
              "3": 1,
              "4": 1,
              "5": 1,
              "6": 1
            },
            "category": "Defense",
            "keyword": "Wind"
          }
        ],
        "starterDeck": {
          "size": 13,
          "totalCost": 13,
          "slots": [
            {
              "name": "Vital Strike",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Vital Strike",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Vital Strike",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Vital Strike",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Whirlwind Kick",
              "cost": 2,
              "level": 1
            },
            {
              "name": "Quick Jab",
              "cost": 0,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Tactical Guard",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Wind's Protection",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Guard & Blast",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Alchemy Bomb Talisman",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Alchemy Bomb Talisman",
              "cost": 1,
              "level": 1
            },
            {
              "name": "Instant Bomb Talisman",
              "cost": 1,
              "level": 1
            }
          ]
        }
      }
    ]
  };
})(typeof window !== "undefined" ? window : globalThis);
