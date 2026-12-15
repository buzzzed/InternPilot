// Local display hints for the application map only. No network lookups or profile writes.
// US employer cities from the Fortune 1000 (2024) HQ fields, scoped to the employer directory:
// https://github.com/BenaventC/master101/blob/main/fortune1000_2024.csv
// Additional corporate locations: https://ir.spacex.com/faqs-and-contact/,
// https://lightmatter.co/contact-us/ and https://semiconductor.samsung.com/about-us/global-network/
const cities: Record<string, string[]> = {
  "Arlington, VA": ["Boeing", "RTX", "The Boeing Company"],
  "Atlanta, GA": ["Southern Company"],
  "Austin, TX": ["Tesla"],
  "Baltimore, MD": ["Constellation Energy"],
  "Bellevue, WA": ["PACCAR"],
  "Bethesda, MD": ["Lockheed Martin"],
  "Boise, ID": ["Micron", "Micron Technology"],
  "Boston, MA": ["Toast"],
  "Cambridge, MA": ["Moderna"],
  "Chantilly, VA": ["Parsons"],
  "Charlotte, NC": ["Duke Energy", "Honeywell", "Nucor"],
  "Chicago, IL": ["GE HealthCare"],
  "Cincinnati, OH": ["Procter & Gamble"],
  "Columbus, IN": ["Cummins"],
  "Cupertino, CA": ["Apple"],
  "Dallas, TX": ["AECOM", "ATI", "Jacobs", "Texas Instruments"],
  "Dearborn, MI": ["Ford", "Ford Motor Company"],
  "Denver, CO": ["Newmont"],
  "Detroit, MI": ["General Motors"],
  "Downers Grove, IL": ["Dover"],
  "Duluth, GA": ["AGCO"],
  "Foster City, CA": ["Gilead Sciences"],
  "Fremont, CA": ["Lam Research"],
  "Glenview, IL": ["Illinois Tool Works"],
  "Houston, TX": ["Baker Hughes", "ConocoPhillips", "Halliburton", "Phillips 66", "Westlake"],
  "Indianapolis, IN": ["Corteva", "Eli Lilly"],
  "Irvine, CA": ["Edwards Lifesciences", "Rivian", "Rivian Automotive"],
  "Irving, TX": ["Caterpillar", "Celanese", "Fluor", "Kimberly-Clark"],
  "Kingsport, TN": ["Eastman"],
  "Lincolnshire, IL": ["Zebra Technologies", "Zebra"],
  "Los Gatos, CA": ["Netflix"],
  "Lynchburg, VA": ["BWXT"],
  "Marlborough, MA": ["Boston Scientific"],
  "McLean, VA": ["Capital One"],
  "Melbourne, FL": ["L3Harris", "L3Harris Technologies"],
  "Menlo Park, CA": ["Meta", "Meta Platforms"],
  "Midland, MI": ["Dow"],
  "Milwaukee, WI": ["Rockwell Automation"],
  "Moline, IL": ["John Deere"],
  "Mountain View, CA": ["Google", "Alphabet", "Lightmatter"],
  "New Britain, CT": ["Stanley Black & Decker"],
  "New Brunswick, NJ": ["Johnson & Johnson"],
  "New York, NY": ["BlackRock", "Goldman Sachs", "JPMorgan Chase", "Morgan Stanley", "Peloton", "Pfizer"],
  "Newport News, VA": ["HII"],
  "Omaha, NE": ["Kiewit"],
  "Palm Beach Gardens, FL": ["Carrier"],
  "Palo Alto, CA": ["Broadcom", "HP"],
  "Pasadena, CA": ["Tetra Tech"],
  "Philadelphia, PA": ["Carpenter Technology"],
  "Phoenix, AZ": ["Freeport-McMoRan"],
  "Pittsburgh, PA": ["Alcoa", "U.S. Steel"],
  "Portage, MI": ["Stryker"],
  "Princeton, NJ": ["Bristol Myers Squibb"],
  "Providence, RI": ["Textron"],
  "Rahway, NJ": ["Merck"],
  "Redmond, WA": ["Microsoft"],
  "Reston, VA": ["General Dynamics"],
  "Richmond, VA": ["Dominion Energy"],
  "Round Rock, TX": ["Dell Technologies", "Dell"],
  "Saint Paul, MN": ["3M"],
  "San Antonio, TX": ["Valero"],
  "San Diego, CA": ["Qualcomm", "ResMed"],
  "San Francisco, CA": ["Airbnb", "Autodesk", "DoorDash", "Dropbox", "Instacart", "Lyft", "Pinterest", "Salesforce", "Twilio", "Uber", "Visa"],
  "San Jose, CA": ["Adobe", "Cadence", "Cisco", "PayPal", "Western Digital", "Samsung Semiconductor", "Cisco Systems"],
  "San Mateo, CA": ["Roblox"],
  "Santa Clara, CA": ["AMD", "Applied Materials", "Intel", "NVIDIA", "ServiceNow", "Advanced Micro Devices"],
  "Santa Monica, CA": ["Snap"],
  "Santa Rosa, CA": ["Keysight Technologies"],
  "Seattle, WA": ["Amazon", "Amazon.com"],
  "Spring, TX": ["ExxonMobil"],
  "St. Louis, MO": ["Emerson"],
  "Starbase, TX": ["SpaceX", "Space Exploration Technologies"],
  "Sunnyvale, CA": ["Intuitive Surgical", "Synopsys"],
  "Tempe, AZ": ["First Solar"],
  "Thousand Oaks, CA": ["Amgen"],
  "Waltham, MA": ["Thermo Fisher Scientific"],
  "Washington, DC": ["Danaher"],
  "Wilmington, DE": ["DuPont"],
};

function key(name: string) {
  return name.toLowerCase().trim()
    .replace(/[, .]+(?:incorporated|inc|llc|corp|corporation|ltd)\.?$/, "")
    .replace(/[^a-z0-9]/g, "");
}

const lookup = new Map<string, string>();
for (const [city, names] of Object.entries(cities)) {
  for (const name of names) lookup.set(key(name), city);
}

export function headquarters(company?: string | null) {
  return company ? lookup.get(key(company)) : undefined;
}
