const getWord = () => {
  const words = [
"banana","toilet","dinosaur","unicorn","pancake","spaceship","ninja","ghost","octopus","broom","alien","turtle","popcorn","helicopter","volcano","pirate","snail","robot","donut","zombie",
"penguin","cactus","mermaid","sloth","sandwich","monster","butterfly","dragon","cow","pillow","cookie","whale","marshmallow","pumpkin","spaghetti","umbrella","parrot","guitar","snowman","burrito",
"cloud","frog","toothbrush","castle","lollipop","moon","duck","beard","rainbow","icecream","firetruck","pencil","camera","pizza","vampire","toaster","tent","scooter","raincoat","crown","broomstick",
"burger","mermaid","cupcake","mushroom","toiletpaper","fish","penguin","rocket","hotdog","bubble","tiger","elephant","mouse","coconut","beachball","boat","apple","wizard","chair","leaf",
"candy","carrot","snail","spoon","balloon","butter","socks","banana","panda","donkey","giraffe","duckling","cactus","snowflake","piglet","caterpillar","toaster","taco","robot","kangaroo",
"hedgehog","cheeseburger","lamp","blanket","trophy","bicycle","cookie","penguin","raincoat","pumpkin","tooth","sandcastle","fireplace","jellyfish","skateboard","octopus","popsicle","broom","trashcan","cactus",
"rubberduck","glove","key","crown","mirror","telescope","bathtub","anchor","icecube","mop","parachute","rocketship","wheel","suitcase","airplane","feather","drum","guitar","turtle","slipper",
"popsicle","wagon","pizza","pineapple","bubblegum","umbrella","kite","snake","laptop","watermelon","castle","trophy","toothpaste","alarmclock","cowboy","pillow","ghost","trampoline","balloon","sandwich",
"glue","eraser","campfire","tent","volcano","dolphin","seashell","lantern","shampoo","marble","rollercoaster","igloo","glasses","pancake","waffle","surfboard","sushi","pillow","violin","chocolate",
"soap","parrot","camel","vacuum","muffin","milkshake","donut","grapes","cookie","taco","octopus","mushroom","banana","spaghetti","croissant","bacon","fries","cupcake","noodles","cheese",
"pudding","waffle","popsicle","pancake","toast","hamburger","burrito","omelette","ketchup","sandwich","hotdog","pizza","burger","pasta","icecream","doughnut","salad","cookie","muffin","popcorn",
"potato","carrot","broccoli","tomato","onion","pumpkin","garlic","pepper","chili","mango","grape","orange","apple","watermelon","lemon","cherry","kiwi","strawberry","pineapple","peach",
"panda","turtle","snake","dog","cat","lion","zebra","cow","elephant","hippo","giraffe","fox","rabbit","hamster","monkey","bear","frog","duck","chicken","penguin",
"owl","whale","shark","fish","crab","lobster","seal","bee","butterfly","dragonfly","ant","spider","worm","snail","caterpillar","bat","kangaroo","dolphin","raccoon","pig",
"sheep","goat","camel","squirrel","reindeer","hedgehog","flamingo","parrot","peacock","ostrich","hamster","donkey","koala","mole","rhino","wolf","fox","tiger","cow","pony",
"moon","star","sun","planet","rocket","cloud","rainbow","snow","storm","lightning","fire","mountain","hill","tree","river","lake","beach","ocean","forest","desert",
"castle","house","barn","church","lighthouse","bridge","tower","factory","library","theater","stadium","school","shop","restaurant","bakery","palace","tent","garage","island","cave",
"door","window","roof","chimney","balcony","bed","chair","sofa","lamp","table","rug","carpet","wardrobe","mirror","clock","painting","shelf","desk","curtain","candle",
"pen","pencil","book","eraser","ruler","scissors","marker","tape","notebook","paperclip","envelope","calendar","globe","chalk","paintbrush","crayon","sketchbook","glue","stamp","ink",
"football","basketball","tennis","cricket","bat","ball","glove","helmet","net","whistle","goalpost","skate","ski","surfboard","kite","trophy","backpack","roller","frisbee","trampoline",
"guitar","piano","drum","violin","flute","trumpet","harp","banjo","xylophone","tambourine","saxophone","harmonica","accordion","microphone","speaker","headphones","radio","camera","phone","laptop",
"shirt","pants","dress","skirt","hat","cap","tie","jacket","scarf","belt","boots","socks","gloves","sweater","coat","raincoat","hoodie","jeans","uniform","suit",
"robotdog","tinycat","sleepyduck","angrypotato","dancingbanana","cryingcloud","flyingtoaster","lazycat","crazyfrog","talkingfish","sleepingbear","bubbleduck","angrycarrot","floatingpillow","happycookie","chilldog","grumpybanana","noisycow","sleepyturtle","sneezingdragon",
"tinyghost","discoelephant","sleepytoast","yawningcat","crazyoctopus","happywaffle","hungrypanda","lazymermaid","tinygiraffe","spinningcoin","wigglyworm","smilingdonut","confusedcactus","dancingumbrella","angryfrog","tinyrocket","bouncingpenguin","lonelysandwich","talkingtree","sleepybear",
"funkylion","grumpyturtle","laughingbanana","cryingcupcake","rollingchair","angrybroom","happyspoon","shockedfish","sneakyghost","lonelytaco","sleepyrobot","meltingpopsicle","flyingcow","clumsycat","tinyunicorn","lazyzebra","hungryoctopus","smileyburger","shybunny","coolpenguin",
"bouncyball","tinybee","grumpyshark","dancingpotato","angrysock","sadmushroom","tinyvampire","gigglingsnowman","sleepyduckling","happyturtle","weirdalien","wigglysnake","talkingapple","angryballoon","jumpingdog","flyingtoothbrush","lazyfrog","tinycarrot","nervouscookie","sleepingfox",
"tinyrobot","funkybird","crazydonut","wobblingchair","sleepyghost","tinyfish","grumpyduck","angrybanana","tinyumbrella","happyjelly","singingcat","smilingfrog","jumpingpanda","tiredpotato","angrypizza","tinyspoon","dancingdragon","happytoaster","funnyturtle","sillysocks",
"bouncingburger","yawningdog","tiredunicorn","spinningball","sleepycactus","dizzylion","tinyparrot","flyingpenguin","cryingbunny","tinymermaid","grumpybear","lazybanana","angrydonut","funnyghost","sleepycat","cutefox","tinyfrog","laughingfish","tinyduck","tinybee",
"spinningtop","bouncingcupcake","tinycar","dizzyrobot","cryingspoon","funnyumbrella","tinychair","rollingbottle","happymonkey","dancingfish","smileytoast","wobblytree","sleepyballoon","tinyapple","lazyburger","talkingdog","sleepycarrot","crazypenguin","smilingstar","tinybanana",
"angrychair","tinybear","happybee","funnypotato","bouncypencil","tinyplanet","lazyfish","angrydustbin","tinyclock","cryingflower","talkinglamp","jumpingduck","tinybroom","smilingcupcake","bouncingapple","sleepypillow","funnybanana","grumpysock","flyinghat","tinycup",
"tinyglove","singingpenguin","rollingpizza","lazychair","cryingdonut","tinyfish","angrycloud","tinybird","happyspoon","sleepysandwich","tinyumbrella","dancingrobot","tinyballoon","funnycat","lazyfox","grumpybroom","sleepybanana","cryingfrog","tinyplant","jumpingdog",
"tinyduckling","smilingcookie","happytoothbrush","dancinghat","tinyparrot","sleepyburger","tinytoast","tinycarrot","tinyrobotdog","flyingfish","tinycactus","smilingbottle","tinybee","tinyapple","tinybroomstick","rollingcupcake","sleepyghost","bouncingdonut","tinybanana","grumpycat"
  ];
  return words[Math.floor(Math.random() * words.length)];
};

module.exports = getWord;
