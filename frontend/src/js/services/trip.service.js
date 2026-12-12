/**
 * // Đường dẫn: frontend/src/js/services/trip.service.js
 * Alias tương thích ngược -> re-export từ trips.service.js
 */

import { tripsService } from './trips.service.js';

export { tripsService };

export class TripService {
  static getTrips(params) {
    return tripsService.listTrips(params);
  }
  static createTrip(tripData) {
    return tripsService.generateTripPlan(tripData);
  }
}
